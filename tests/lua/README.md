# Offline addon interaction checks

The Python test executes the **actual packaged addon Lua** using the pinned
development dependency `lupa==2.8`, explicitly importing `lupa.lua51.LuaRuntime`.
The fixture exercises JSON → validated runtime projection → `Data.lua` → real
`GuideV2.lua` and `Core.lua` callbacks. Smaller cases isolate disclosure, Unicode
links, faction eligibility and map failures. No game is launched.

`wow_stubs.lua` supplies only the API methods used by the addon. Unknown methods
fail. It records visible text, media and clicks, but does **not** reproduce font
measurement, HTML parsing, protected-client behavior or image decoding. Those
remain actual-client checks, as does final visual presentation.

## API sources

The offline target is Retail **12.1.5 (70961)**, represented by Blizzard UI source
commit `ab5cb850a3f65e742959e379c4689353a2f4549f`. Declarations were checked directly
on November 19, 2026:

- [SimpleHTML API](https://github.com/Gethe/wow-ui-source/blob/ab5cb850a3f65e742959e379c4689353a2f4549f/Interface/AddOns/Blizzard_APIDocumentationGenerated/SimpleHTMLAPIDocumentation.lua):
  `GetContentHeight()` returns height; `SetFontObject(textType,font)`,
  `SetJustifyH(textType,justifyH)`, `SetHyperlinkFormat(format)` and `SetText(text,ignoreMarkup=false)`.
- [Frame API](https://github.com/Gethe/wow-ui-source/blob/ab5cb850a3f65e742959e379c4689353a2f4549f/Interface/AddOns/Blizzard_APIDocumentationGenerated/SimpleFrameAPIDocumentation.lua):
  `SetHyperlinksEnabled(enabled)`; hyperlink propagation documentation identifies
  `OnHyperlinkClick` among frame hyperlink handlers. Calls target ordinary addon
  frames, with no secure templates or combat-control integration.
- [Map API](https://github.com/Gethe/wow-ui-source/blob/ab5cb850a3f65e742959e379c4689353a2f4549f/Interface/AddOns/Blizzard_APIDocumentationGenerated/MapDocumentation.lua):
  `CanSetUserWaypointOnMap(uiMapID)` and `SetUserWaypoint(point)` return booleans;
  `OpenWorldMap(uiMapID)` is subject to client restrictions. The adapter catches
  failures and does not report map success when unavailable.
- [UiMapPoint](https://github.com/Gethe/wow-ui-source/blob/ab5cb850a3f65e742959e379c4689353a2f4549f/Interface/AddOns/Blizzard_ObjectAPI/Mainline/UiMapPoint.lua):
  `CreateFromCoordinates(mapID,x,y,z)` constructs `uiMapID` and a `CreateVector2D`
  position. Exact source copies and map data provenance are under the Stage 0
  map-catalog artifacts.

Links are made solely from preverified complete text segments. Source text is
escaped as text, including pipe-based WoW markup and HTML; no Unicode string
offsets are used. Each hyperlink callback captures only the allowed destinations
in its currently visible paragraph. Reset hides and clears pooled text, images
and callbacks; a disclosure change also clears an open wiki-copy modal.
