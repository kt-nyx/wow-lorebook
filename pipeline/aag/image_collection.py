"""Bounded public source collection and immutable image-pack admission.

The native researcher discovers page URLs; this host component extracts only
observed assets. It has no browser, credential, inferred-URL or model dispatch.
"""

from __future__ import annotations

import asyncio
import io
import ipaddress
import json
import socket
import time
import warnings
from collections.abc import Callable, Sequence
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup
from PIL import Image, UnidentifiedImageError

from pipeline.aag.image_contracts import (
    FrozenImagePack,
    ImageCandidate,
    ImageCollectionLimits,
    ImageInspection,
    ImageSelection,
    ImageSetReview,
    ImageStageOperation,
    OriginalImage,
    PreparedImage,
    SourcePage,
    TargetRetailState,
)
from pipeline.research.runtime import atomic_bytes, atomic_json, digest, run_lock, safe_id
from pipeline.research.visual_evidence import inspect_image_bytes


class ImageCollectionError(ValueError):
    """An acknowledged read failed or a fixed collection opportunity ended."""


def provider_family(url: str) -> str:
    """Group known publisher/CDN aliases without claiming registrable-domain parsing."""
    host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    groups = {
        "blizzard": ("blizzard.com", "gamespress.com", "akamaihd.net", "blz-contentstack.com"),
        "warcraft-wiki": ("warcraft.wiki.gg",),
        "wowhead": ("wowhead.com", "zamimg.com"),
        "mmo-champion": ("mmo-champion.com",),
    }
    for family, domains in groups.items():
        if any(host == d or host.endswith("." + d) for d in domains):
            return family
    # Hosted blogs are separate authors; do not collapse all *.blogspot/weebly.
    return host


def _public_url(url: str) -> str:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.port not in {None, 443}
    ):
        raise ImageCollectionError("Only public HTTPS URLs without user credentials are eligible")
    if parsed.hostname.lower() in {"localhost", "localhost.localdomain"}:
        raise ImageCollectionError("Local source destination is ineligible")
    try:
        ip = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        ip = None
    if ip is not None and not ip.is_global:
        raise ImageCollectionError("Nonpublic source destination is ineligible")
    return urlunsplit(parsed._replace(fragment=""))


def _resolve(host: str) -> list[str]:
    return list({item[4][0] for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)})


def _checked_file(root: Path, path: str) -> Path:
    value = (root / path).resolve()
    if not value.is_relative_to(root.resolve()):
        raise ImageCollectionError("Image evidence path escapes its collection directory")
    return value


def _save_exact(path: Path, value: Any) -> None:
    if path.exists():
        if json.loads(path.read_bytes()) != value:
            raise ImageCollectionError("Immutable image evidence changed")
    else:
        atomic_json(path, value)


def inspect_original(
    data: bytes, *, max_bytes: int = 16 * 1024 * 1024, max_pixels: int = 40_000_000
) -> tuple[str, int, int]:
    """Original bounds are intentionally larger than transport bounds."""
    if not 0 < len(data) <= max_bytes:
        raise ImageCollectionError("Original image byte bound exceeded")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as im:
                fmt, (width, height) = im.format, im.size
                if (
                    fmt not in {"JPEG", "PNG"}
                    or width * height > max_pixels
                    or getattr(im, "n_frames", 1) != 1
                ):
                    raise ImageCollectionError(
                        "Unsupported original format, pixel size or frame count"
                    )
                im.verify()
            with Image.open(io.BytesIO(data)) as im:
                im.load()
    except (
        OSError,
        UnidentifiedImageError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise ImageCollectionError("Invalid original image") from exc
    return "image/jpeg" if fmt == "JPEG" else "image/png", width, height


def _prepare_bytes(raw: bytes, crop_box: Sequence[int] | None) -> tuple[bytes, str]:
    _, width, height = inspect_original(raw)
    box = tuple(crop_box) if crop_box is not None else None
    if box is not None:
        if (
            len(box) != 4
            or any(type(v) is not int for v in box)
            or not 0 <= box[0] < box[2] <= width
            or not 0 <= box[1] < box[3] <= height
        ):
            raise ImageCollectionError("Crop box must lie within the retained original")
    if box is None:
        try:
            inspect_image_bytes(raw)
            return raw, "unchanged.v1"
        except ValueError:
            pass
    with Image.open(io.BytesIO(raw)) as im:
        if box is not None:
            im = im.crop(box)
        im.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        if "A" in im.getbands() or im.mode == "P" and "transparency" in im.info:
            im.convert("RGBA").save(output, "PNG", compress_level=6)
        else:
            im.convert("RGB").save(output, "JPEG", quality=95, optimize=True)
    data = output.getvalue()
    inspect_image_bytes(data)
    return data, "crop_fit.v1" if box is not None else "fit.v1"


class ImageCollector:
    def __init__(
        self,
        root: Path,
        *,
        limits: ImageCollectionLimits | None = None,
        resolver: Callable[[str], Sequence[str]] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.limits = limits or ImageCollectionLimits()
        self.resolver, self.transport = resolver or _resolve, transport
        self.state_path = self.root / "collection-state.json"
        with run_lock(self.root / "ownership"):
            if self.state_path.exists():
                state = json.loads(self.state_path.read_bytes())
                if ImageCollectionLimits.model_validate(state["limits"]) != self.limits:
                    raise ImageCollectionError("Saved collection limits changed")
            else:
                state = {
                    "limits": self.limits.model_dump(mode="json"),
                    "started_at": time.time(),
                    "deadline": time.time() + self.limits.deadline_seconds,
                    "page_attempts": 0,
                    "candidate_attempts": 0,
                    "http_attempts": 0,
                    "blocked_families": [],
                }
                atomic_json(self.state_path, state)

    def _state(self) -> dict[str, Any]:
        return json.loads(self.state_path.read_bytes())

    def _claim(self, kind: str, url: str) -> None:
        state = self._state()
        if time.time() >= state["deadline"]:
            raise ImageCollectionError("Original collection deadline expired")
        if provider_family(url) in state["blocked_families"]:
            raise ImageCollectionError("Provider already blocked; choose an independent route")
        key, cap = (
            ("page_attempts", self.limits.max_pages)
            if kind == "page"
            else ("candidate_attempts", self.limits.max_candidates)
        )
        if state[key] >= cap:
            raise ImageCollectionError("Collection attempt ceiling reached")
        state[key] += 1
        atomic_json(self.state_path, state)

    def _block(self, url: str) -> None:
        state = self._state()
        state["blocked_families"] = sorted(set(state["blocked_families"]) | {provider_family(url)})
        atomic_json(self.state_path, state)

    async def _fetch_async(self, url: str, bound: int) -> tuple[bytes, dict[str, Any]]:
        state = self._state()
        seconds = min(self.limits.fetch_deadline_seconds, state["deadline"] - time.time())
        if seconds <= 0:
            raise ImageCollectionError("Original collection deadline expired")
        chain = []
        current = _public_url(url)
        async with asyncio.timeout(seconds):
            async with httpx.AsyncClient(
                transport=self.transport,
                follow_redirects=False,
                timeout=httpx.Timeout(seconds, connect=min(10, seconds)),
                headers={"User-Agent": "Lorebook-image-research/1.0"},
            ) as client:
                for hop in range(self.limits.max_redirects + 1):
                    current = _public_url(current)
                    addresses = await asyncio.to_thread(self.resolver, urlsplit(current).hostname)
                    if not addresses or any(
                        not ipaddress.ip_address(value).is_global for value in addresses
                    ):
                        raise ImageCollectionError("DNS resolved a nonpublic image destination")
                    state = self._state()
                    if state["http_attempts"] >= self.limits.max_http_attempts:
                        raise ImageCollectionError("HTTP attempt ceiling reached")
                    state["http_attempts"] += 1
                    atomic_json(self.state_path, state)
                    async with client.stream("GET", current) as response:
                        metadata = {
                            "final_url": str(response.url),
                            "http_status": response.status_code,
                            "content_type": response.headers.get("content-type", ""),
                            "redirect_chain": chain,
                        }
                        if response.status_code in {301, 302, 303, 307, 308}:
                            if hop == self.limits.max_redirects or not response.headers.get(
                                "location"
                            ):
                                raise ImageCollectionError("Redirect bound or missing location")
                            chain.append(current)
                            current = urljoin(current, response.headers["location"])
                            continue
                        if response.status_code in {401, 403, 429}:
                            self._block(url)
                            return b"", metadata
                        if response.status_code != 200:
                            return b"", metadata
                        data = bytearray()
                        async for chunk in response.aiter_bytes():
                            data.extend(chunk)
                            if len(data) > bound:
                                raise ImageCollectionError("Response byte bound exceeded")
                        return bytes(data), metadata
        raise ImageCollectionError("Image fetch did not produce a resource")

    def _fetch(self, url: str, bound: int) -> tuple[bytes, dict[str, Any]]:
        return asyncio.run(self._fetch_async(url, bound))

    def collect_page(self, url: str, operation_id: str) -> SourcePage:
        safe_id(operation_id)
        url = _public_url(url)
        path = self.root / "pages" / f"{operation_id}.json"
        with run_lock(self.root / "ownership"):
            if path.exists():
                old = json.loads(path.read_bytes())
                if old.get("requested_url") != url:
                    raise ImageCollectionError("Saved page request changed")
                return SourcePage.model_validate(old)
            self._claim("page", url)
            page = {
                "id": operation_id,
                "requested_url": url,
                "final_url": url,
                "provider_family": provider_family(url),
                "received_at": time.time(),
                "status": "unavailable",
            }
            # A pending receipt consumes its original slot even across interruption.
            atomic_json(path, {**page, "error": "Page fetch pending; no automatic repeat"})
            try:
                data, meta = self._fetch(url, self.limits.max_page_bytes)
                page.update(meta)
                if meta["http_status"] != 200:
                    page["status"] = (
                        "blocked" if meta["http_status"] in {401, 403, 429} else "unavailable"
                    )
                    page["error"] = f"Source returned HTTP {meta['http_status']}"
                elif "html" not in meta[
                    "content_type"
                ].lower() and not data.lstrip().lower().startswith((b"<!doctype html", b"<html")):
                    page.update(status="invalid", error="Source is not an HTML page")
                else:
                    h = sha256(data).hexdigest()
                    body = self.root / "objects" / f"{h}.html"
                    if not body.exists():
                        atomic_bytes(body, data)
                    page.update(
                        status="received",
                        body_path=body.relative_to(self.root).as_posix(),
                        body_sha256=h,
                        byte_length=len(data),
                    )
            except (ValueError, OSError, httpx.HTTPError, TimeoutError) as exc:
                page.update(status="unavailable", error=f"{type(exc).__name__}: {exc}")
            result = SourcePage.model_validate(page)
            atomic_json(path, result.model_dump(mode="json"))
            return result

    def extract_candidates(self, page: SourcePage) -> list[ImageCandidate]:
        if page.status != "received" or page.body_path is None:
            return []
        raw = _checked_file(self.root, page.body_path).read_bytes()
        if sha256(raw).hexdigest() != page.body_sha256:
            raise ImageCollectionError("Retained source page changed")
        return extract_candidates(page, raw)

    def acquire(self, candidate: ImageCandidate, operation_id: str) -> OriginalImage:
        safe_id(operation_id)
        path = self.root / "acquisitions" / f"{operation_id}.json"
        with run_lock(self.root / "ownership"):
            if path.exists():
                value = json.loads(path.read_bytes())
                if value["candidate"] != candidate.model_dump(mode="json"):
                    raise ImageCollectionError("Saved candidate request changed")
                if value["status"] != "received":
                    raise ImageCollectionError(value.get("error", "Candidate was not acquired"))
                result = OriginalImage.model_validate(value["original"])
                _verify_original(result, self.root)
                return result
            # Only an exact offered occurrence in this immutable captured page is eligible.
            pages = [
                SourcePage.model_validate_json(p.read_bytes())
                for p in (self.root / "pages").glob("*.json")
            ]
            source = next((p for p in pages if p.id == candidate.source_page_id), None)
            if source is None or candidate not in self.extract_candidates(source):
                raise ImageCollectionError("Candidate is not an observed source-page asset")
            self._claim("candidate", candidate.asset_url)
            receipt = {
                "candidate": candidate.model_dump(mode="json"),
                "status": "pending",
                "error": "Acquisition pending; no automatic repeat",
            }
            atomic_json(path, receipt)
            try:
                data, meta = self._fetch(candidate.asset_url, self.limits.max_original_bytes)
                receipt.update(meta)
                if meta["http_status"] != 200:
                    raise ImageCollectionError(f"Asset returned HTTP {meta['http_status']}")
                mime, width, height = inspect_original(
                    data,
                    max_bytes=self.limits.max_original_bytes,
                    max_pixels=self.limits.max_original_pixels,
                )
                h = sha256(data).hexdigest()
                target = self.root / "objects" / (h + (".jpg" if mime == "image/jpeg" else ".png"))
                if not target.exists():
                    atomic_bytes(target, data)
                # Core acquisition proof has no circular hash of its own final wrapper.
                core = {
                    "candidate": candidate.model_dump(mode="json"),
                    **meta,
                    "bytes_sha256": h,
                    "byte_length": len(data),
                    "received_at": time.time(),
                }
                proof_path = self.root / "acquisitions" / f"{operation_id}.proof.json"
                _save_exact(proof_path, core)
                original = OriginalImage(
                    id="original-" + h[:20],
                    candidate_id=candidate.id,
                    source_page_id=candidate.source_page_id,
                    path=target.relative_to(self.root).as_posix(),
                    bytes_sha256=h,
                    byte_length=len(data),
                    mime_type=mime,
                    width=width,
                    height=height,
                    fetched_url=meta["final_url"],
                    received_at=core["received_at"],
                    acquisition_path=proof_path.relative_to(self.root).as_posix(),
                    acquisition_sha256=sha256(proof_path.read_bytes()).hexdigest(),
                    redirect_chain=meta["redirect_chain"],
                    served_content_type=meta["content_type"],
                )
                receipt.update(
                    status="received", error=None, original=original.model_dump(mode="json")
                )
                atomic_json(path, receipt)
                return original
            except (ValueError, OSError, httpx.HTTPError, TimeoutError) as exc:
                receipt.update(status="unavailable", error=f"{type(exc).__name__}: {exc}")
                atomic_json(path, receipt)
                raise ImageCollectionError(receipt["error"]) from exc

    def prepare(
        self,
        original: OriginalImage,
        *,
        purpose: str,
        neutral_id: str,
        crop_box: Sequence[int] | None = None,
        source_kind: str = "unknown",
        use_scope: str = "static_scene",
    ) -> PreparedImage:
        safe_id(neutral_id)
        raw = _verify_original(original, self.root)
        data, recipe = _prepare_bytes(raw, crop_box)
        mime, width, height = inspect_image_bytes(data)
        h = sha256(data).hexdigest()
        target = self.root / "prepared" / (h + (".jpg" if mime == "image/jpeg" else ".png"))
        if not target.exists():
            atomic_bytes(target, data)
        return PreparedImage(
            id=neutral_id,
            original_id=original.id,
            original_sha256=original.bytes_sha256,
            path=target.relative_to(self.root).as_posix(),
            bytes_sha256=h,
            byte_length=len(data),
            mime_type=mime,
            width=width,
            height=height,
            purpose=purpose,
            recipe=recipe,
            crop_box=tuple(crop_box) if crop_box is not None else None,
            source_kind=source_kind,
            use_scope=use_scope,
        )


def extract_candidates(page: SourcePage, raw: bytes) -> list[ImageCandidate]:
    """Literal linked originals, conventional image references and press previews."""
    if sha256(raw).hexdigest() != page.body_sha256:
        raise ImageCollectionError("Source extraction bytes differ from page snapshot")
    soup = BeautifulSoup(raw, "html.parser")
    rows, seen = [], set()
    for index, node in enumerate(soup.find_all(["img", "source", "a", "div", "li"]), 1):
        attrs = []
        if node.get("data-preview"):
            attrs.append(("data-preview", node["data-preview"]))
        if node.name == "a" and node.get("href"):
            href = node["href"]
            if (
                urlsplit(href).path.lower().endswith((".jpg", ".jpeg", ".png"))
                or node.get("data-lightbox")
                or "lightbox" in " ".join(node.get("class", []))
            ):
                attrs.append(("href", href))
        if node.name in {"img", "source"}:
            for key in ("src", "data-src"):
                if node.get(key):
                    attrs.append((key, node[key]))
            if node.get("srcset"):
                attrs.extend(
                    ("srcset", value.strip().split()[0])
                    for value in node["srcset"].split(",")
                    if value.strip()
                )
        for kind, offered in attrs:
            try:
                url = _public_url(urljoin(page.final_url, str(offered)))
            except ValueError:
                continue
            if url in seen:
                continue
            seen.add(url)
            figure = node.find_parent("figure")
            caption = figure.find("figcaption") if figure else None
            heading = node.find_previous(["h1", "h2", "h3", "h4"])
            label = (
                caption.get_text(" ", strip=True)
                if caption
                else str(
                    node.get("data-description")
                    or node.get("data-title")
                    or node.get("title")
                    or node.get("alt")
                    or ""
                )
            )
            rows.append(
                ImageCandidate(
                    id="candidate-"
                    + digest(
                        {"page": page.body_sha256, "occurrence": index, "kind": kind, "url": url}
                    )[:20],
                    source_page_id=page.id,
                    source_page_sha256=page.body_sha256,
                    source_page_url=page.final_url,
                    asset_url=url,
                    occurrence=f"element-{index}/{kind}",
                    association=kind,
                    caption=label[:2000],
                    heading=heading.get_text(" ", strip=True)[:1000] if heading else "",
                    asset_guid=node.get("data-guid") or node.get("data-fileguid"),
                )
            )
    # Append metadata only after the historical enumeration. Adding <meta> to
    # that enumeration would silently change old occurrence-based identities.
    title = soup.find("meta", attrs={"property": "og:title"})
    for index, node in enumerate(soup.find_all("meta"), 1):
        if node.get("property") != "og:image" or not node.get("content"):
            continue
        try:
            url = _public_url(urljoin(page.final_url, str(node["content"])))
        except ValueError:
            continue
        if url in seen:
            continue
        seen.add(url)
        alt = ""
        for following in node.find_next_siblings("meta"):
            if following.get("property") == "og:image":
                break
            if following.get("property") == "og:image:alt":
                alt = str(following.get("content", ""))
                break
        rows.append(ImageCandidate(
            id="candidate-" + digest({"page": page.body_sha256,
                "occurrence": f"meta-{index}", "kind": "meta", "url": url})[:20],
            source_page_id=page.id, source_page_sha256=page.body_sha256,
            source_page_url=page.final_url, asset_url=url,
            occurrence=f"meta-{index}/content", association="meta",
            caption=(alt or (str(title.get("content", "")) if title else ""))[:2000],
            heading=str(title.get("content", ""))[:1000] if title else ""))
    return rows


def candidate_source_context(
    candidate: ImageCandidate, page: SourcePage, root: Path, *, max_chars: int = 600
) -> str:
    """Read nearby source prose as private, untrusted evidence, never writer context.

    Resolve the exact already-observed occurrence in the retained HTML. Position
    labels distinguish a preceding caption from text introducing the next image;
    they do not assert that all nearby prose describes the selected pixels.
    """
    if max_chars < 1:
        raise ValueError("Source context must have a positive character bound")
    if page.status != "received" or not page.body_path:
        raise ImageCollectionError("Source context needs a retained received page")
    raw = _checked_file(Path(root), page.body_path).read_bytes()
    if candidate not in extract_candidates(page, raw):
        raise ImageCollectionError("Source context candidate is not an observed association")
    soup = BeautifulSoup(raw, "html.parser")
    if candidate.association == "meta":
        return f"image metadata: {candidate.caption}"[:max_chars] if candidate.caption else ""
    index = int(candidate.occurrence.split("/", 1)[0].removeprefix("element-"))
    node = soup.find_all(["img", "source", "a", "div", "li"])[index - 1]
    if node.find_parent(["nav", "header", "footer", "aside"]):
        return ""
    block = (node.find_parent("figure")
             or node.find_parent("table", class_="tr-caption-container")
             or node.find_parent("p") or node)
    # A linked image may sit in a Blogger separator div without a paragraph.
    if block is node and node.name in {"img", "source", "a"}:
        parent = node.parent
        if parent.name == "a":
            parent = parent.parent
        if (
            parent.name == "div"
            and len(parent.find_all("img")) <= 1
            and not parent.find(["p", "h1", "h2", "nav"])
        ):
            block = parent

    def plain(value) -> str:
        fragment = BeautifulSoup(str(value), "html.parser")
        for hidden in fragment.find_all(["script", "style", "nav", "header", "footer", "aside"]):
            hidden.decompose()
        return " ".join(fragment.get_text(" ", strip=True).split())

    parts = []
    sibling = block.previous_sibling
    while sibling is not None and (not str(sibling).strip() or getattr(sibling, "name", None) == "br"):
        sibling = sibling.previous_sibling
    if sibling is not None and getattr(sibling, "name", None) in {None, "p", "figcaption"}:
        text = plain(sibling)
        if text and not (getattr(sibling, "name", None) and sibling.find("img")):
            parts.append(f"preceding: {text}")
    text = plain(block)
    if text:
        parts.append(f"image block: {text}")
    sibling = block.next_sibling
    while sibling is not None and (not str(sibling).strip() or getattr(sibling, "name", None) == "br"):
        sibling = sibling.next_sibling
    if sibling is not None and getattr(sibling, "name", None) in {None, "p", "figcaption"}:
        text = plain(sibling)
        if text and not (getattr(sibling, "name", None) and sibling.find("img")):
            parts.append(f"following: {text}")
    return "\n".join(parts)[:max_chars]


def _verify_original(original: OriginalImage, root: Path) -> bytes:
    data = _checked_file(root, original.path).read_bytes()
    if len(data) != original.byte_length or sha256(data).hexdigest() != original.bytes_sha256:
        raise ImageCollectionError("Original image bytes changed")
    if inspect_original(data) != (original.mime_type, original.width, original.height):
        raise ImageCollectionError("Original decoded metadata changed")
    proof = _checked_file(root, original.acquisition_path).read_bytes()
    if sha256(proof).hexdigest() != original.acquisition_sha256:
        raise ImageCollectionError("Original acquisition proof changed")
    return data


def pack_digest(pack: FrozenImagePack | dict[str, Any]) -> str:
    value = pack.model_dump(mode="json") if isinstance(pack, FrozenImagePack) else dict(pack)
    value.pop("pack_sha256", None)
    return digest(value)


def pack_attachments(pack: FrozenImagePack, base_dir: Path | None = None) -> list[dict[str, Any]]:
    from pipeline.ai.codex_image_inputs import PreparedImageAssetV1

    root = Path(base_dir or pack.root_dir)
    return [
        {
            "asset": PreparedImageAssetV1(
                id=f"image-{i:02d}",
                bytes_sha256=item.bytes_sha256,
                byte_length=item.byte_length,
                mime_type=item.mime_type,
                width=item.width,
                height=item.height,
            ).model_dump(mode="json"),
            "path": str(_checked_file(root, item.path)),
        }
        for i, item in enumerate(pack.images, 1)
    ]


def prepared_attachments(images: Sequence[PreparedImage], root: Path) -> list[dict[str, Any]]:
    from pipeline.ai.codex_image_inputs import PreparedImageAssetV1

    if not 1 <= len(images) <= 3:
        raise ImageCollectionError("Inspection groups contain one to three views")
    return [
        {
            "asset": PreparedImageAssetV1(
                id=f"image-{i:02d}",
                bytes_sha256=item.bytes_sha256,
                byte_length=item.byte_length,
                mime_type=item.mime_type,
                width=item.width,
                height=item.height,
            ).model_dump(mode="json"),
            "path": str(_checked_file(root, item.path)),
        }
        for i, item in enumerate(images, 1)
    ]


def verify_frozen_pack(
    pack: FrozenImagePack,
    task: Any = None,
    base_dir: Path | None = None,
    verify_native: bool = True,
) -> None:
    root = Path(base_dir or pack.root_dir).resolve()
    if pack_digest(pack) != pack.pack_sha256:
        raise ImageCollectionError("Frozen image pack changed")
    if task is not None and (
        pack.subject_id != task.subject.id or pack.depiction_id != task.depiction.id
    ):
        raise ImageCollectionError("Image pack belongs to a different task/depiction")
    if (
        pack.target_state.subject_id != pack.subject_id
        or pack.target_state.depiction_id != pack.depiction_id
        or pack.target_state.status != "confirmed"
    ):
        raise ImageCollectionError("Image pack target state is not confirmed")
    ids = [item.id for item in pack.images]
    hashes = [item.bytes_sha256 for item in pack.images]
    if (
        len(set(ids)) != len(ids)
        or len(set(hashes)) != len(hashes)
        or pack.review.status != "sufficient"
        or pack.selection.selected_ids != ids
        or pack.review.image_ids != ids
        or pack.review.prepared_sha256s != hashes
    ):
        raise ImageCollectionError("Whole-place image selection/review is not sufficient or bound")
    originals = {item.id: item for item in pack.originals}
    pages = {item.id: item for item in pack.pages}
    candidates = {item.id: item for item in pack.candidates}
    operations = {item.operation_id: item for item in pack.stage_operations}
    views = {item.id: item for item in pack.inspection_views}
    if (
        len(operations) != len(pack.stage_operations)
        or len(originals) != len(pack.originals)
        or len(pages) != len(pack.pages)
        or len(candidates) != len(pack.candidates)
        or len(views) != len(pack.inspection_views)
    ):
        raise ImageCollectionError("Duplicate image evidence identity")
    for original in pack.originals:
        candidate = candidates.get(original.candidate_id)
        page = pages.get(original.source_page_id)
        if candidate is None or page is None or page.body_path is None or page.status != "received":
            raise ImageCollectionError("Original image lost observed source association")
        body = _checked_file(root, page.body_path).read_bytes()
        if candidate not in extract_candidates(page, body):
            raise ImageCollectionError("Original candidate is not offered by retained source page")
        proof = json.loads(_checked_file(root, original.acquisition_path).read_bytes())
        if (
            proof.get("candidate") != candidate.model_dump(mode="json")
            or proof.get("bytes_sha256") != original.bytes_sha256
            or proof.get("final_url") != original.fetched_url
        ):
            raise ImageCollectionError("Original acquisition differs from observed candidate")
    for item in [*pack.inspection_views, *pack.images]:
        original = originals.get(item.original_id)
        if original is None or item.original_sha256 != original.bytes_sha256:
            raise ImageCollectionError("Prepared image lost original association")
        raw = _verify_original(original, root)
        data = _checked_file(root, item.path).read_bytes()
        expected, recipe = _prepare_bytes(raw, item.crop_box)
        if (
            data != expected
            or recipe != item.recipe
            or len(data) != item.byte_length
            or sha256(data).hexdigest() != item.bytes_sha256
            or inspect_image_bytes(data) != (item.mime_type, item.width, item.height)
        ):
            raise ImageCollectionError("Prepared image/recipe differs from original")
    selected_inspections = []
    for image in pack.images:
        inspection = next(
            (
                i
                for i in pack.inspections
                if i.original_id == image.original_id
                and i.decision.status == "accepted"
                and i.decision.safe_for_writer
            ),
            None,
        )
        if inspection is None:
            raise ImageCollectionError("Selected image lacks accepted actual-pixel inspection")
        view = views.get(inspection.inspected_image_id)
        op = operations.get(inspection.operation_id)
        if (
            view is None
            or view.bytes_sha256 != inspection.inspected_sha256
            or view.original_id != image.original_id
            or op is None
            or op.role != "inspection"
        ):
            raise ImageCollectionError("Inspection delivery or native operation binding is missing")
        if inspection.decision.image_id != view.id:
            raise ImageCollectionError("Inspection judgment belongs to another input")
        if (
            inspection.decision.crop_box is not None
            and tuple(inspection.decision.crop_box) != image.crop_box
        ):
            raise ImageCollectionError("Writer preparation differs from approved inspection crop")
        selected_inspections.append(inspection)
    review_op = operations.get(pack.review.operation_id)
    if review_op is None or review_op.role != "set_review":
        raise ImageCollectionError("Independent set review operation is missing")
    discovered_target = False
    for op in pack.stage_operations:
        receipt_path = _checked_file(root, op.receipt_path)
        if sha256(receipt_path.read_bytes()).hexdigest() != op.receipt_sha256:
            raise ImageCollectionError("Image-stage native receipt changed")
        request = json.loads((receipt_path.parent / "codex-request.json").read_bytes())
        if request.get("operation_id") != op.operation_id or request.get("role") != op.role:
            raise ImageCollectionError(
                "Image-stage operation identity differs from native producer"
            )
        if verify_native:
            from pipeline.ai.codex_web_client import verify_saved_web_session

            native = verify_saved_web_session(
                receipt_path, expected_request_fingerprint=op.request_fingerprint
            )
            if native.usage != op.usage:
                raise ImageCollectionError("Image-stage usage differs from producer")
            value = native.value
        else:
            normalized = json.loads((receipt_path.parent / "codex-web-result.json").read_bytes())
            if normalized.get("request_fingerprint") != op.request_fingerprint:
                raise ImageCollectionError("Image-stage normalized result identity changed")
            value = normalized["value"]
        if op.role in {"inspection", "set_review"}:
            if request.get("payload", {}).get("target_state") != pack.target_state.model_dump(
                mode="json"
            ):
                raise ImageCollectionError(
                    "Image-stage target-state input differs from frozen pack"
                )
        if op.role == "discovery" and value.get("target_state") == pack.target_state.model_dump(
            mode="json"
        ):
            discovered_target = True
        if op.role == "inspection":
            decisions = value.get("inspections", [])
            for inspection in selected_inspections:
                if (
                    inspection.operation_id == op.operation_id
                    and inspection.decision.model_dump(mode="json") not in decisions
                ):
                    raise ImageCollectionError("Inspection judgment differs from native producer")
        if op.operation_id == pack.review.operation_id:
            expected_review = {
                key: getattr(pack.review, key)
                for key in ("status", "image_ids", "objections", "reason")
            }
            if value != expected_review:
                raise ImageCollectionError("Set review judgment differs from native producer")
        if op.role in {"inspection", "set_review"}:
            receipt = json.loads(receipt_path.read_bytes())
            delivery = receipt.get("image_delivery") or {}
            delivered = [item["bytes_sha256"] for item in delivery.get("attachments", [])]
            if (
                op.role == "set_review"
                and op.operation_id == pack.review.operation_id
                and delivered != hashes
            ):
                raise ImageCollectionError(
                    "Set reviewer did not receive every final image in order"
                )
            for inspection in selected_inspections:
                if (
                    inspection.operation_id == op.operation_id
                    and inspection.inspected_sha256 not in delivered
                ):
                    raise ImageCollectionError("Inspector did not receive bound actual image")
    if not discovered_target:
        raise ImageCollectionError("Target state lacks matching discovery producer")


def freeze_pack(
    *,
    root: Path,
    subject_id: str,
    depiction_id: str,
    target_state: TargetRetailState,
    pages: list[SourcePage],
    candidates: list[ImageCandidate],
    originals: list[OriginalImage],
    inspection_views: list[PreparedImage],
    images: list[PreparedImage],
    inspections: list[ImageInspection],
    selection: ImageSelection,
    review: ImageSetReview,
    stage_operations: list[ImageStageOperation],
    verify_native: bool = True,
) -> FrozenImagePack:
    pack = FrozenImagePack(
        subject_id=subject_id,
        depiction_id=depiction_id,
        root_dir=str(Path(root).resolve()),
        target_state=target_state,
        pages=pages,
        candidates=candidates,
        originals=originals,
        inspection_views=inspection_views,
        images=images,
        inspections=inspections,
        selection=selection,
        review=review,
        stage_operations=stage_operations,
        pack_sha256="0" * 64,
    )
    pack = pack.model_copy(update={"pack_sha256": pack_digest(pack)})
    verify_frozen_pack(pack, verify_native=verify_native)
    _save_exact(Path(root) / "packs" / f"{pack.pack_sha256}.json", pack.model_dump(mode="json"))
    return pack
