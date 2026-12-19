"""Interpret observed source links without granting acquisition permission."""

from urllib.parse import quote, urljoin

from pipeline.research.captures import LinkRecord, SourceIdentity


def source_link_url(identity: SourceIdentity, acquisition_format: str, link: LinkRecord) -> str | None:
    """Keep raw wiki titles distinct from literal URLs and unresolved templates."""
    if acquisition_format != "revision_wikitext" or link.kind == "unknown":
        # ExternalLink nodes retain kind=unknown in the capture schema. Their
        # article-looking paths never authorize rewriting an external URL.
        return urljoin(identity.canonical_url, link.href)
    if link.kind == "transclusion" and link.target_title is None:
        return None
    if link.href.startswith(("https://", "http://", "//")):
        return urljoin(identity.canonical_url, link.href)
    if link.href.startswith("#") and not link.target_title:
        base = identity.canonical_url.split("#", 1)[0]
    elif link.target_title:
        title = quote(link.target_title.replace(" ", "_"), safe="/:'")
        base = urljoin(identity.canonical_url, "/wiki/" + title)
    else:
        return None
    return base + ("#" + quote(link.fragment, safe="") if link.fragment is not None else "")
