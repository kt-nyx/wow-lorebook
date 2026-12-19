-- Offline API double, not a simulation of layout, rendering or protected client
-- behavior. Unknown methods deliberately fail rather than silently passing tests.
UIParent, UISpecialFrames, SlashCmdList = {}, {}, {}
GameFontHighlight, GameFontNormal, GameFontNormalLarge = "highlight", "normal", "large"
GameFontHighlightSmall, GameFontNormalSmall = "highlight-small", "normal-small"
TestFaction, TestMapAllowed, TestWaypointSet = "Alliance", true, true
TestWidgets, TestMapCalls = {}, {}
function UnitFactionGroup(unit) assert(unit == "player"); return TestFaction end
function CreateVector2D(x, y) return { x = x, y = y } end
UiMapPoint = {}
function UiMapPoint.CreateFromCoordinates(mapID, x, y, z)
  return {uiMapID = mapID, position = CreateVector2D(x, y), z = z}
end
C_Map = {}
function C_Map.CanSetUserWaypointOnMap(id)
  TestMapCalls[#TestMapCalls + 1] = {kind = "can", id = id}
  return TestMapAllowed
end
function C_Map.SetUserWaypoint(point)
  TestMapCalls[#TestMapCalls + 1] = {kind = "set", point = point}
  return TestWaypointSet
end
function C_Map.OpenWorldMap(id) TestMapCalls[#TestMapCalls + 1] = {kind = "open", id = id} end

local methods = {}
local function widget(kind, name, parent)
  local item = {kind = kind, name = name, parent = parent, scripts = {}, shown = true, width = 687, height = 1}
  setmetatable(item, {__index = methods})
  TestWidgets[#TestWidgets + 1] = item
  return item
end
function CreateFrame(kind, name, parent, template)
  local item = widget(kind, name, parent)
  if template == "BasicFrameTemplateWithInset" then item.TitleBg = widget("Frame", nil, item) end
  return item
end
function methods:CreateFontString() return widget("FontString", nil, self) end
function methods:CreateTexture() return widget("Texture", nil, self) end
function methods:SetFontObject(kind, font)
  if self.kind == "SimpleHTML" then assert(kind == "p" and font) end
  self.font = font or kind
end
function methods:SetJustifyH(kind, value)
  if self.kind == "SimpleHTML" then assert(kind == "p" and value == "LEFT") end
end
function methods:ClearAllPoints() end
function methods:SetPoint(...) self.point = {...} end
function methods:SetWidth(value) self.width = value end
function methods:GetWidth() return self.width end
function methods:SetHeight(value) self.height = value end
function methods:SetSize(w, h) self.width, self.height = w, h end
function methods:SetText(text) self.text = text end
function methods:GetStringHeight() return 20 end
function methods:GetContentHeight() assert(self.kind == "SimpleHTML"); return 40 end
function methods:Show() self.shown = true end
function methods:Hide() self.shown = false end
function methods:SetShown(value) self.shown = value end
function methods:EnableMouse() end
function methods:EnableMouseWheel() end
function methods:GetName() return self.name end
function methods:SetScrollChild(item) self.scrollChild = item end
function methods:SetOrientation() end
function methods:SetThumbTexture() end
function methods:SetScript(event, fn) self.scripts[event] = fn end
function methods:SetVerticalScroll(value) self.scroll = value end
function methods:GetVerticalScroll() return self.scroll or 0 end
function methods:GetVerticalScrollRange() return 400 end
function methods:SetValue(value)
  self.value = value
  if self.scripts.OnValueChanged then self.scripts.OnValueChanged(self, value) end
end
function methods:SetMinMaxValues() end
function methods:UpdateScrollChildRect() end
function methods:SetEnabled(value) self.enabled = value end
function methods:SetFrameStrata() end
function methods:SetAutoFocus() end
function methods:SetFocus() end
function methods:HighlightText() end
function methods:SetHyperlinkFormat(value) self.hyperlinkFormat = value end
function methods:SetHyperlinksEnabled(value) self.hyperlinksEnabled = value end
function methods:SetTexture(value) self.texture = value end

function TestVisible(item)
  if item.shown == false then return false end
  return not item.parent or item.parent == UIParent or TestVisible(item.parent)
end
function TestClick(text)
  for _, item in ipairs(TestWidgets) do
    if item.kind == "Button" and TestVisible(item) and item.text == text then
      assert(item.enabled ~= false and item.scripts.OnClick, "Unusable button: " .. text)
      item.scripts.OnClick(item)
      return item
    end
  end
  error("No visible button: " .. text)
end
