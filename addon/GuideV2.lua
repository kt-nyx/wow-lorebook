local _, bundle = ...
local GuideV2 = {}
bundle.GuideV2 = GuideV2

function GuideV2.isPage(page)
  return page and (page.schema_version == "zone_guide.v2" or page.schema_version == "instance_guide.v2")
end

local function clearCopyModal(app)
  if app.copyFrame then
    app.copyFrame:Hide()
    app.copyFrame.edit:SetText("")
  end
end

function GuideV2.beginVisit(app)
  app.guideReveal = false
  clearCopyModal(app)
end

function GuideV2.faction()
  local faction = UnitFactionGroup and UnitFactionGroup("player")
  return (faction == "Alliance" or faction == "Horde") and faction or "unknown"
end

local function eligible(audience, faction)
  return audience == "shared" or (faction ~= "unknown" and audience == faction:lower())
end
GuideV2.eligible = eligible

function GuideV2.visibleCharacters(page, context)
  local result = {}
  for _, entry in ipairs(page.characters or {}) do
    if eligible(entry.audience, context.faction) then
      local portrait = context.disclosure == "revealed" and entry.revealed or entry.default
      if portrait then
        local roles = entry.initial_roles or {}
        local role = context.faction ~= "unknown" and roles[context.faction:lower()] or nil
        role = role or roles.shared
        result[#result + 1] = { portrait = portrait, role = role }
      end
    end
  end
  return result
end

-- Source strings are text, never HTML or WoW markup. Segments already carry exact
-- Unicode text, so links never need byte offsets or substring reconstruction.
local function escape(text)
  return (text:gsub("|", "||"):gsub("&", "&amp;"):gsub("<", "&lt;")
    :gsub(">", "&gt;"):gsub('"', "&quot;"):gsub("\n", "<br/>"))
end

local function referenceURLs(page)
  local urls = {}
  for _, ref in ipairs(page.references or {}) do urls[ref.id] = ref.wiki_url end
  return urls
end

local function rich(app, frame, value, urls)
  if not value or not value.text or value.text == "" then return end
  frame.guideRichCount = (frame.guideRichCount or 0) + 1
  frame.guideRich = frame.guideRich or {}
  local widget = frame.guideRich[frame.guideRichCount]
  if not widget then
    widget = CreateFrame("SimpleHTML", nil, frame.content)
    widget:SetFontObject("p", GameFontHighlight)
    widget:SetJustifyH("p", "LEFT")
    widget:SetHyperlinkFormat("|cff71d5ff|H%s|h%s|h|r")
    widget:SetHyperlinksEnabled(true)
    frame.guideRich[frame.guideRichCount] = widget
  end
  local chunks, allowed = {}, {}
  if value.segments and #value.segments > 0 then
    for _, segment in ipairs(value.segments) do
      local text = escape(segment.text)
      local id = segment.reference_id
      -- Only application-created links for this visible paragraph are actionable.
      if id and urls[id] and id:match("^[%w_-]+$") then
        allowed["lorebook:" .. id] = urls[id]
        chunks[#chunks + 1] = '<a href="lorebook:' .. id .. '">' .. text .. '</a>'
      else
        chunks[#chunks + 1] = text
      end
    end
  else
    chunks[1] = escape(value.text)
  end
  widget:ClearAllPoints()
  widget:SetPoint("TOPLEFT", frame.content, "TOPLEFT", 0, -frame.contentHeight)
  widget:SetWidth(frame.content:GetWidth())
  widget:SetScript("OnHyperlinkClick", function(_, link)
    if allowed[link] then app:ShowWikiCopyModal(allowed[link]) end
  end)
  widget:SetText("<html><body><p>" .. table.concat(chunks) .. "</p></body></html>")
  local height = math.max(widget:GetContentHeight(), 1)
  widget:SetHeight(height)
  widget:Show()
  frame.contentHeight = frame.contentHeight + height + 8
end

function GuideV2.resetWidgets(frame)
  for _, widget in ipairs(frame.guideRich or {}) do
    widget:Hide()
    widget:SetScript("OnHyperlinkClick", nil)
    widget:SetText("")
  end
  for _, texture in ipairs(frame.guideImages or {}) do
    texture:Hide()
    texture:SetTexture(nil)
  end
  frame.guideRichCount, frame.guideImageCount = 0, 0
end

local function image(frame, ref, assets)
  local asset = ref and assets and assets[ref.asset_id]
  if not asset or not asset.path then return end
  -- The bundle validator owns media acquisition. Runtime only reads packaged files.
  local path = asset.path
  if path:find("\\", 1, true) or path:find(":", 1, true) or path:match("^/") then return end
  for component in path:gmatch("[^/]+") do
    if component == ".." then return end
  end
  frame.guideImageCount = (frame.guideImageCount or 0) + 1
  frame.guideImages = frame.guideImages or {}
  local texture = frame.guideImages[frame.guideImageCount]
  if not texture then
    texture = frame.content:CreateTexture(nil, "ARTWORK")
    frame.guideImages[frame.guideImageCount] = texture
  end
  local sourceWidth, sourceHeight = math.max(asset.width or 1, 1), math.max(asset.height or 1, 1)
  local scale = math.min(math.max(0, math.min(160, frame.content:GetWidth())) / sourceWidth, 120 / sourceHeight)
  local width, height = sourceWidth * scale, sourceHeight * scale
  texture:ClearAllPoints()
  texture:SetPoint("TOPLEFT", frame.content, "TOPLEFT", 0, -frame.contentHeight)
  texture:SetSize(width, height)
  texture:SetTexture("Interface\\AddOns\\Lorebook\\" .. path:gsub("/", "\\"))
  texture:Show()
  frame.contentHeight = frame.contentHeight + height + 8
end

local function validNumber(value, minimum, maximum)
  return type(value) == "number" and value == value and value >= minimum and value <= maximum
end

function GuideV2.showMap(target)
  if not target or not validNumber(target.ui_map_id, 1, math.huge)
    or target.ui_map_id % 1 ~= 0 or target.ui_map_id == math.huge
    or not validNumber(target.x, 0, 1) or not validNumber(target.y, 0, 1) then
    return false
  end
  if not C_Map or not C_Map.CanSetUserWaypointOnMap or not C_Map.SetUserWaypoint
    or not C_Map.OpenWorldMap or not UiMapPoint or not UiMapPoint.CreateFromCoordinates then return false end
  -- Pinned Retail 12.1.5 API: map-space coordinates, not legacy AreaIDs.
  local ok, success = pcall(function()
    if not C_Map.CanSetUserWaypointOnMap(target.ui_map_id) then return false end
    local point = UiMapPoint.CreateFromCoordinates(target.ui_map_id, target.x, target.y)
    if not C_Map.SetUserWaypoint(point) then return false end
    C_Map.OpenWorldMap(target.ui_map_id)
    return true
  end)
  return ok and success or false
end

local function parentZone(data, id)
  for _, zone in ipairs(data.zones or {}) do if zone.id == id then return zone end end
end

function GuideV2.render(app, frame, page, data, helpers)
  local label, button = helpers.label, helpers.button
  local urls = referenceURLs(page)
  local function section(heading, value)
    label(frame, heading, GameFontNormalLarge)
    rich(app, frame, value, urls)
  end
  section("At a glance", page.at_a_glance)
  if page.schema_version == "zone_guide.v2" then section("Currently", page.currently)
  else section("Overview", page.overview) end
  label(frame, "History", GameFontNormalLarge)
  for _, chapter in ipairs(page.history_sections or {}) do
    label(frame, chapter.heading, GameFontNormal)
    rich(app, frame, chapter.body, urls)
  end
  local faction = GuideV2.faction()
  if page.schema_version == "zone_guide.v2" then
    label(frame, "Landmarks", GameFontNormalLarge)
    for _, site in ipairs(page.landmarks or {}) do
      local target = site.target_guide_id and data.instances[site.target_guide_id]
      -- Nonverbal site icons distinguish guide kinds; visible labels stay in-world.
      local icon = site.instance_kind == "raid" and "Interface\\Icons\\INV_Misc_Key_14"
        or site.instance_kind == "dungeon" and "Interface\\Icons\\INV_Misc_Key_10" or nil
      if target then button(frame, site.name, function() app:OpenPage(target) end, icon)
      else label(frame, site.name, GameFontNormal) end
      label(frame, site.type_label, GameFontHighlightSmall)
      image(frame, site.image, data.assets)
      rich(app, frame, site.summary, urls)
      if site.wiki_url then
        local url = site.wiki_url
        button(frame, "Wiki Link", function() app:ShowWikiCopyModal(url) end)
      end
    end
    local hasVisibleStories = false
    for _, story in ipairs(page.story_invitations or {}) do
      if eligible(story.faction, faction) then
        if not hasVisibleStories then
          label(frame, "Local Affairs", GameFontNormalLarge)
          hasVisibleStories = true
        end
        label(frame, story.title, GameFontNormal)
        rich(app, frame, story.call_to_action, urls)
        label(frame, story.giver_name, GameFontHighlightSmall)
        local target = story.map_target
        button(frame, "Show on map", function()
          if not GuideV2.showMap(target) then
            -- Interaction feedback is outside the lore text; never claim success.
            app:Render("Map destination is unavailable.")
          end
        end)
        if story.wiki_url then
          local url = story.wiki_url
          button(frame, "Wiki Link", function() app:ShowWikiCopyModal(url) end)
        end
      end
    end
  else
    label(frame, "Characters", GameFontNormalLarge)
    -- Identical opt-in control on every instance, independent of hidden cast.
    button(frame, app.guideReveal and "Conceal character spoilers" or "Reveal character spoilers", function()
      app.guideReveal = not app.guideReveal
      clearCopyModal(app)
      app:Render()
    end)
    local context = {faction = faction, disclosure = app.guideReveal and "revealed" or "concealed"}
    for _, entry in ipairs(GuideV2.visibleCharacters(page, context)) do
      local portrait = entry.portrait
      label(frame, portrait.name, GameFontNormal)
      if entry.role then label(frame, entry.role:gsub("^%l", string.upper), GameFontHighlightSmall) end
      image(frame, portrait.image, data.assets)
      rich(app, frame, portrait.description, urls)
      if portrait.wiki_url then
        local url = portrait.wiki_url
        button(frame, "Wiki Link", function() app:ShowWikiCopyModal(url) end)
      end
    end
    local parent = parentZone(data, page.parent_zone_id)
    if parent then button(frame, parent.name, function() app:OpenPage(parent) end) end
  end
end
