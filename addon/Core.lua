local _, bundle = ...
local data = bundle and bundle.data or { zones = {}, instances = {} }
local GuideV2 = bundle and bundle.GuideV2
local Lorebook = { history = {} }
_G.Lorebook = Lorebook

local function plain(text)
  -- A pipe begins markup in WoW font strings. Treat sourced names and prose as text.
  return (text:gsub("|", "||"))
end

local function addLabel(frame, text, font)
  if not text or text == "" then return end
  frame.labelCount = frame.labelCount + 1
  local label = frame.labels[frame.labelCount]
  if not label then
    label = frame.content:CreateFontString(nil, "OVERLAY")
    label:SetJustifyH("LEFT")
    frame.labels[frame.labelCount] = label
  end
  label:SetFontObject(font or GameFontHighlight)
  label:ClearAllPoints()
  label:SetPoint("TOPLEFT", frame.content, "TOPLEFT", 0, -frame.contentHeight)
  label:SetWidth(frame.content:GetWidth())
  label:SetText(plain(text))
  label:Show()
  frame.contentHeight = frame.contentHeight + label:GetStringHeight() + 8
end

local function addButton(frame, text, action, icon)
  frame.buttonCount = frame.buttonCount + 1
  local button = frame.buttons[frame.buttonCount]
  if not button then
    button = CreateFrame("Button", nil, frame.content, "UIPanelButtonTemplate")
    frame.buttons[frame.buttonCount] = button
  end
  button:ClearAllPoints()
  button:SetPoint("TOPLEFT", frame.content, "TOPLEFT", 0, -frame.contentHeight)
  button:SetSize(math.min(frame.content:GetWidth(), 420), 24)
  button:SetText(plain(text))
  button:SetScript("OnClick", action)
  if button.guideIcon then button.guideIcon:Hide(); button.guideIcon:SetTexture(nil) end
  if icon then
    if not button.guideIcon then
      button.guideIcon = button:CreateTexture(nil, "OVERLAY")
      button.guideIcon:SetPoint("LEFT", button, "LEFT", 4, 0)
      button.guideIcon:SetSize(18, 18)
    end
    button.guideIcon:SetTexture(icon)
    button.guideIcon:Show()
  end
  button:Show()
  frame.contentHeight = frame.contentHeight + 32
end

local function section(frame, heading, body)
  if not body or body == "" then return end
  addLabel(frame, heading, GameFontNormalLarge)
  addLabel(frame, body)
end

local function ensureFrame()
  if Lorebook.frame then return Lorebook.frame end
  local frame = CreateFrame("Frame", "LorebookFrame", UIParent, "BasicFrameTemplateWithInset")
  frame:SetSize(740, 510)
  frame:SetPoint("CENTER")
  frame:EnableMouse(true)
  frame:Hide()
  frame.title = frame:CreateFontString(nil, "OVERLAY", "GameFontHighlight")
  frame.title:SetPoint("LEFT", frame.TitleBg, "LEFT", 8, 0)
  table.insert(UISpecialFrames, frame:GetName())

  frame.scroll = CreateFrame("ScrollFrame", nil, frame)
  frame.scroll:SetPoint("TOPLEFT", frame, "TOPLEFT", 20, -39)
  frame.scroll:SetPoint("BOTTOMRIGHT", frame, "BOTTOMRIGHT", -33, 45)
  frame.scroll:EnableMouseWheel(true)
  frame.content = CreateFrame("Frame", nil, frame.scroll)
  frame.content:SetSize(687, 1)
  frame.scroll:SetScrollChild(frame.content)
  frame.scrollbar = CreateFrame("Slider", nil, frame)
  frame.scrollbar:SetPoint("TOPLEFT", frame.scroll, "TOPRIGHT", 9, 0)
  frame.scrollbar:SetPoint("BOTTOMRIGHT", frame.scroll, "BOTTOMRIGHT", 23, 0)
  frame.scrollbar:SetOrientation("VERTICAL")
  frame.scrollbar:SetThumbTexture("Interface\\Buttons\\UI-ScrollBar-Knob")
  frame.scrollbar:SetScript("OnValueChanged", function(_, offset)
    frame.scroll:SetVerticalScroll(offset)
  end)
  frame.scroll:SetScript("OnMouseWheel", function(_, delta)
    local offset = math.min(frame.scroll:GetVerticalScrollRange(), frame.scroll:GetVerticalScroll() - delta * 42)
    frame.scrollbar:SetValue(math.max(0, offset))
  end)
  frame.labels, frame.buttons = {}, {}

  frame.back = CreateFrame("Button", nil, frame, "UIPanelButtonTemplate")
  frame.back:SetSize(90, 24)
  frame.back:SetPoint("BOTTOMLEFT", frame, "BOTTOMLEFT", 12, 12)
  frame.back:SetText("Back")
  frame.back:SetScript("OnClick", function() Lorebook:GoBack() end)

  frame.wiki = CreateFrame("Button", nil, frame, "UIPanelButtonTemplate")
  frame.wiki:SetSize(120, 24)
  frame.wiki:SetPoint("BOTTOMRIGHT", frame, "BOTTOMRIGHT", -12, 12)
  frame.wiki:SetText("Wiki Link")
  frame.wiki:SetScript("OnClick", function()
    if Lorebook.current and Lorebook.current.wiki_url then
      Lorebook:ShowWikiCopyModal(Lorebook.current.wiki_url)
    end
  end)
  Lorebook.frame = frame
  return frame
end

function Lorebook:ShowWikiCopyModal(url)
  if not self.copyFrame then
    local copyFrame = CreateFrame("Frame", "LorebookCopyModal", UIParent, "BasicFrameTemplateWithInset")
    copyFrame:SetSize(560, 140)
    copyFrame:SetPoint("CENTER")
    copyFrame:SetFrameStrata("DIALOG")
    copyFrame:EnableMouse(true)
    copyFrame:Hide()
    table.insert(UISpecialFrames, copyFrame:GetName())
    copyFrame.title = copyFrame:CreateFontString(nil, "OVERLAY", "GameFontHighlight")
    copyFrame.title:SetPoint("LEFT", copyFrame.TitleBg, "LEFT", 8, 0)
    copyFrame.title:SetText("Copy Warcraft Wiki Link")
    copyFrame.edit = CreateFrame("EditBox", nil, copyFrame, "InputBoxTemplate")
    copyFrame.edit:SetSize(500, 28)
    copyFrame.edit:SetPoint("TOP", copyFrame, "TOP", 0, -46)
    copyFrame.edit:SetAutoFocus(false)
    copyFrame.edit:SetScript("OnEscapePressed", function() copyFrame:Hide() end)
    copyFrame.desc = copyFrame:CreateFontString(nil, "OVERLAY", "GameFontNormalSmall")
    copyFrame.desc:SetPoint("TOPLEFT", copyFrame.edit, "BOTTOMLEFT", 0, -10)
    copyFrame.desc:SetText("Press Ctrl+C to copy, then close.")
    self.copyFrame = copyFrame
  end
  self.copyFrame.edit:SetText(url)
  self.copyFrame:Show()
  self.copyFrame.edit:SetFocus()
  self.copyFrame.edit:HighlightText()
end

local function addCards(frame, heading, cards)
  if not cards or #cards == 0 then return end
  addLabel(frame, heading, GameFontNormalLarge)
  for _, card in ipairs(cards) do
    addLabel(frame, card.name or card.title, GameFontNormal)
    if card.faction == "alliance" or card.faction == "horde" then
      addLabel(frame, card.faction == "alliance" and "Alliance" or "Horde", GameFontHighlightSmall)
    end
    addLabel(frame, card.summary or card.cta_hook)
    if card.wiki_url then
      local url = card.wiki_url
      addButton(frame, "Wiki Link", function() Lorebook:ShowWikiCopyModal(url) end)
    end
  end
end

local function renderPage(frame, page)
  section(frame, "At a glance", page.at_a_glance)
  section(frame, "Currently", page.currently)
  section(frame, "Overview", page.overview)
  if page.story_activities and #page.story_activities > 0 then
    addLabel(frame, "Story activities", GameFontNormalLarge)
    for _, text in ipairs(page.story_activities) do addLabel(frame, text) end
  end
  if page.history_sections and #page.history_sections > 0 then
    addLabel(frame, "History", GameFontNormalLarge)
    for _, chapter in ipairs(page.history_sections) do
      addLabel(frame, chapter.heading, GameFontNormal)
      addLabel(frame, chapter.body)
    end
  end
  addCards(frame, "Local stories", page.major_questlines)
  addCards(frame, "Factions", page.major_factions)
  addCards(frame, "Locations", page.location_cards)
  addCards(frame, "Key characters", page.key_characters)
  if page.instance_links and #page.instance_links > 0 then
    addLabel(frame, "Related sites", GameFontNormalLarge)
    for _, link in ipairs(page.instance_links) do
      local target = link.target_id and data.instances[link.target_id]
      local url = link.wiki_url
      if target then
        addButton(frame, link.name, function() Lorebook:OpenPage(target) end)
      elseif url then
        addButton(frame, link.name .. " (Wiki)", function() Lorebook:ShowWikiCopyModal(url) end)
      else
        addLabel(frame, link.name, GameFontNormal)
      end
      addLabel(frame, link.summary)
    end
  end
  if page.references and #page.references > 0 then
    addLabel(frame, "References", GameFontNormalLarge)
    for _, reference in ipairs(page.references) do
      local url = reference.wiki_url
      addButton(frame, reference.label, function() Lorebook:ShowWikiCopyModal(url) end)
    end
  end
end

function Lorebook:Render(message)
  local frame = ensureFrame()
  for _, label in ipairs(frame.labels) do label:Hide(); label:SetText("") end
  for _, button in ipairs(frame.buttons) do
    button:Hide(); button:SetText(""); button:SetScript("OnClick", nil)
    if button.guideIcon then button.guideIcon:Hide(); button.guideIcon:SetTexture(nil) end
  end
  if GuideV2 then GuideV2.resetWidgets(frame) end
  frame.labelCount, frame.buttonCount, frame.contentHeight = 0, 0, 0
  frame:Show()

  local page = self.current
  local title = page and page.name or "Lorebook"
  frame.title:SetText(plain(data.preview and (title .. " (Preview)") or title))
  frame.back:SetEnabled(#self.history > 0)
  frame.wiki:SetEnabled(page and page.wiki_url ~= nil or false)
  if page then
    if GuideV2 and GuideV2.isPage(page) then
      addLabel(frame, message, GameFontHighlightSmall)
      GuideV2.render(self, frame, page, data, {label = addLabel, button = addButton})
    else renderPage(frame, page) end
  else
    addLabel(frame, message)
    if #data.zones == 0 then
      addLabel(frame, "No guide pages are installed.")
    end
    for _, zone in ipairs(data.zones) do
      local target = zone
      addButton(frame, zone.name, function() Lorebook:OpenPage(target) end)
    end
  end
  frame.content:SetHeight(math.max(frame.contentHeight, 1))
  frame.scroll:UpdateScrollChildRect()
  local range = frame.scroll:GetVerticalScrollRange()
  frame.scrollbar:SetMinMaxValues(0, range)
  frame.scrollbar:SetValue(0)
  frame.scrollbar:SetShown(range > 0)
  frame.scroll:SetVerticalScroll(0)
end

function Lorebook:OpenPage(page)
  table.insert(self.history, self.current or false)
  self.current = page
  if GuideV2 then GuideV2.beginVisit(self) end
  self:Render()
end

function Lorebook:GoBack()
  if #self.history == 0 then return end
  self.current = table.remove(self.history) or nil
  if GuideV2 then GuideV2.beginVisit(self) end
  self:Render()
end

SLASH_LOREBOOK1 = "/lorebook"
SLASH_LOREBOOK2 = "/lore"
SlashCmdList["LOREBOOK"] = function(msg)
  local query = (msg or ""):match("^%s*(.-)%s*$"):lower()
  Lorebook.current, Lorebook.history = nil, {}
  if GuideV2 then GuideV2.beginVisit(Lorebook) end
  if query ~= "" then
    for _, zone in ipairs(data.zones) do
      if zone.id:lower() == query or zone.name:lower() == query then
        Lorebook:OpenPage(zone)
        return
      end
    end
    local instance = data.instances[query]
    if instance then
      Lorebook:OpenPage(instance)
      return
    end
  end
  Lorebook:Render(query ~= "" and "Guide page not found." or nil)
end
