"""Bounded acquisition of explicitly offered wiki files, without a crawler.

File metadata and received pixels have separate hashes. A CDN-served variant
remains a received variant; no upload date or filename establishes game phase.
"""
from __future__ import annotations

import json
import time
from hashlib import sha1
from pathlib import Path
from urllib.parse import urlsplit

from pipeline.research.runtime import atomic_json, run_lock, safe_id
from pipeline.research.visual_evidence import (
    MAX_IMAGE_BYTES,
    MAX_IMAGES,
    ImageAssetV1,
    inspect_image_bytes,
)
from pipeline.research.wiki import WikiClient, WikiUnavailable

_HEADERS = {"date", "etag", "last-modified", "content-type", "content-length", "location",
    "cf-polished", "content-encoding", "cache-control"}


class WikiImageAcquisition:
    """One finite offered-file set; replay exact received bytes/metadata."""

    def __init__(self, wiki: WikiClient, *, offered_file_titles: set[str], max_images: int = MAX_IMAGES) -> None:
        if not 1 <= max_images <= MAX_IMAGES or not offered_file_titles or any(
                not title.startswith("File:") for title in offered_file_titles):
            raise ValueError("Image acquisition needs a bounded explicit File lead set")
        self.wiki, self.titles, self.maximum = wiki, set(offered_file_titles), max_images
        self.folder = Path(wiki.folder) / "images"
        self.folder.mkdir(parents=True, exist_ok=True)

    def acquire(self, file_title: str, *, operation_id: str, caption: str | None = None) -> ImageAssetV1:
        safe_id(operation_id)
        if file_title not in self.titles:
            raise ValueError("Image was not an offered file lead")
        policy = {"offered_file_titles": sorted(self.titles), "max_images": self.maximum,
            "origin": self.wiki.origin, "wiki_id": self.wiki.wiki_id, "max_bytes": MAX_IMAGE_BYTES}
        request = {"file_title": file_title, "caption": caption, "policy": policy}
        receipt_path = self.folder / (operation_id + ".json")
        with run_lock(self.folder):
            if receipt_path.is_file():
                receipt = json.loads(receipt_path.read_bytes())
                if receipt["request"] != request:
                    raise WikiUnavailable("Image operation request changed", operation_id)
                if receipt["status"] != "received":
                    raise WikiUnavailable("Image acquisition interrupted or unavailable", operation_id)
                asset = ImageAssetV1.model_validate(receipt["asset"])
                from pipeline.research.visual_evidence import read_image_asset

                read_image_asset(asset, self.wiki.store)
                return asset
            previous = list(self.folder.glob("*.json"))
            if len(previous) >= self.maximum or (self.wiki.deadline is not None and time.time() >= self.wiki.deadline):
                raise WikiUnavailable("Image acquisition count/deadline reached", operation_id)
            receipt = {"schema_version": "wiki_image_acquisition.v1", "request": request,
                "status": "dispatching", "started_at": time.time()}
            atomic_json(receipt_path, receipt)
            try:
                metadata, _, metadata_hash = self.wiki._request({"action": "query", "titles": file_title,
                    "prop": "imageinfo|revisions", "iiprop": "url|size|sha1|timestamp|extmetadata",
                    "rvprop": "ids|timestamp|content", "rvslots": "main"}, operation_id + "-metadata")
                pages = metadata["query"]["pages"]
                if len(pages) != 1 or pages[0].get("ns") != 6 or "missing" in pages[0]:
                    raise ValueError("File metadata lacks one actual file identity")
                page = pages[0]
                info = page["imageinfo"][0]
                url = info["url"]
                parsed, approved = urlsplit(url), urlsplit(self.wiki.origin)
                if (parsed.scheme != "https" or parsed.netloc != approved.netloc or parsed.username
                        or parsed.password or not parsed.path.startswith("/images/")):
                    raise ValueError("Image URL is not on the metadata origin")
                if self.wiki.claim_attempt is not None:
                    self.wiki.claim_attempt(operation_id + "-pixels")
                with self.wiki.client.stream("GET", url, headers={"User-Agent": self.wiki.user_agent},
                        follow_redirects=False) as response:
                    receipt.update(url=str(response.url), http_status=response.status_code,
                        headers={k: v for k, v in response.headers.items() if k.casefold() in _HEADERS},
                        metadata_sha256=metadata_hash, redirect_chain=[])
                    if response.status_code != 200:
                        raise ValueError("Image response is not a direct successful resource")
                    chunks, total = [], 0
                    for chunk in response.iter_bytes():
                        total += len(chunk)
                        if total > MAX_IMAGE_BYTES:
                            raise ValueError("Image response exceeds byte limit")
                        chunks.append(chunk)
                    data = b"".join(chunks)
                raw_hash = self.wiki.store.put_raw(data)
                receipt.update(bytes_sha256=raw_hash, byte_length=len(data))
                mime, width, height = inspect_image_bytes(data)
                if receipt["headers"].get("content-type", "").split(";", 1)[0].strip() != mime:
                    raise ValueError("Image response MIME differs from decoded format")
                if (width, height) != (info["width"], info["height"]):
                    raise ValueError("Served image dimensions differ from original metadata")
                original = sha1(data).hexdigest() == info["sha1"] and len(data) == info["size"]
                if not original and "cf-polished" not in receipt["headers"]:
                    raise ValueError("Unexplained served image/original hash mismatch")
                receipt.update(status="received", representation="original" if original else "served_variant",
                    received_at=time.time())
                acquisition_hash = self.wiki.store.put_raw(json.dumps(receipt, sort_keys=True).encode("utf-8"))
                asset = ImageAssetV1(id="img-" + raw_hash[:20], bytes_sha256=raw_hash, byte_length=len(data),
                    mime_type=mime, width=width, height=height, source_id=f"{self.wiki.wiki_id}:file:{page['pageid']}",
                    file_title=page["title"], file_page_id=page["pageid"],
                    file_revision_id=str(page["revisions"][0]["revid"]), source_url=url,
                    acquisition_sha256=acquisition_hash, metadata_sha256=metadata_hash, caption=caption,
                    representation=receipt["representation"], reported_original_sha1=info["sha1"],
                    reported_original_size=info["size"])
                receipt["asset"] = asset.model_dump(mode="json")
                atomic_json(receipt_path, receipt)
                return asset
            except Exception as exc:
                receipt.update(status="unavailable", error_type=type(exc).__name__, error=str(exc), ended_at=time.time())
                atomic_json(receipt_path, receipt)
                raise WikiUnavailable("Image acquisition unavailable: " + str(exc), operation_id) from exc
