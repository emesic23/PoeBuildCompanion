-- Headless Path of Building with a small JSON API for the build advisor.
--
-- Loaded by poecraft.pobcalc.worker with the PoB "src" folder as the working directory.
-- Called as a chunk with one argument: a table of host functions
--   { inflate = fn(bytes) -> bytes, deflate = fn(bytes) -> bytes, now_ms = fn() -> number }
-- Returns a table of API functions. Every API function takes and returns a JSON string.

local host = ...

-------------------------------------------------------------------------------
-- Headless bootstrap (adapted from PoB's own HeadlessWrapper.lua)
-------------------------------------------------------------------------------
arg = {} -- PoB reads command-line flags from here
dofile("_SimpleGraphic.def.lua")

function GetVirtualScreenSize() return 1920, 1080 end
function GetTime() return host.now_ms() end
-- PoB's headless stubs return "" here, which silently breaks timeless jewels and
-- anything else stored compressed. Use the host's zlib instead.
function Inflate(data) return host.inflate(data) end
function Deflate(data, isGzip) return host.deflate(data) end

__callbackTable__ = {}
function runCallback(name, ...)
	if __callbackTable__[name] then
		return __callbackTable__[name](...)
	elseif __mainObject__ and __mainObject__[name] then
		return __mainObject__[name](__mainObject__, ...)
	end
end

-- lua-utf8 is a C module in PoB's runtime. The few calls PoB makes outside its UI
-- (number formatting) work on ASCII text, so the byte-based string library is enough.
package.preload["lua-utf8"] = function()
	return {
		find = string.find, gsub = string.gsub, match = string.match, sub = string.sub,
		reverse = string.reverse, len = string.len, lower = string.lower, upper = string.upper,
		char = string.char, byte = string.byte, gmatch = string.gmatch, format = string.format,
		next = function(s, i, step)
			local n = (i or 0) + (step or 1)
			if n < 1 or n > #s then return nil end
			return n
		end,
	}
end

local l_require = require
function require(name)
	if name == "lcurl.safe" then return end -- no network from inside PoB
	return l_require(name)
end

dofile("Launch.lua")
__mainObject__.continuousIntegrationMode = false
runCallback("OnInit")
runCallback("OnFrame")
if __mainObject__.promptMsg then
	error("Path of Building failed to start: " .. tostring(__mainObject__.promptMsg))
end

local json = require("dkjson")
local main = __mainObject__.main
-- The unique and rare item databases load in the background, a slice per frame.
for _ = 1, 10000 do
	if not (main.uniqueDB.loading or main.rareDB.loading) then break end
	runCallback("OnFrame")
end
local build

-------------------------------------------------------------------------------
-- Helpers
-------------------------------------------------------------------------------
local STAT_KEYS = {
	"FullDPS", "CombinedDPS", "TotalDPS", "TotalDotDPS", "Speed",
	"Life", "LifeUnreserved", "EnergyShield", "Mana", "ManaUnreserved", "Ward",
	"Armour", "Evasion", "TotalEHP", "SecondMinimalMaximumHitTaken",
	"PhysicalMaximumHitTaken", "FireMaximumHitTaken", "ColdMaximumHitTaken",
	"LightningMaximumHitTaken", "ChaosMaximumHitTaken",
	"FireResist", "ColdResist", "LightningResist", "ChaosResist",
	"FireResistOverCap", "ColdResistOverCap", "LightningResistOverCap",
	"EffectiveSpellSuppressionChance", "SpellSuppressionChance", "BlockChance", "SpellBlockChance",
	"LifeRegenRecovery", "NetLifeRegen", "Str", "Dex", "Int", "ReqStr", "ReqDex", "ReqInt",
}

local function dpsOf(o)
	if (o.FullDPS or 0) > 0 then return o.FullDPS end
	if o.Minion and (o.Minion.CombinedDPS or 0) > 0 and (o.CombinedDPS or 0) == 0 then
		return o.Minion.CombinedDPS
	end
	return o.CombinedDPS or 0
end

local function pick(o)
	local r = {}
	for _, k in ipairs(STAT_KEYS) do
		local v = o[k]
		if type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge then r[k] = v end
	end
	r.DPS = dpsOf(o)
	if o.Minion then r.MinionDPS = o.Minion.CombinedDPS end
	return r
end

local function stripColors(s)
	if not s then return s end
	return (s:gsub("%^x%x%x%x%x%x%x", ""):gsub("%^%d", ""))
end

local function recalc()
	build.buildFlag = true
	runCallback("OnFrame")
end

local function mainSkillName()
	local env = build.calcsTab.mainEnv
	local skill = env and env.player and env.player.mainSkill
	return skill and skill.activeEffect and skill.activeEffect.grantedEffect.name or nil
end

local function loadoutNames()
	local names = {}
	local list = build.controls.buildLoadouts and build.controls.buildLoadouts.list or {}
	for _, entry in ipairs(list) do
		if type(entry) == "string" and not entry:match("^%^7%^7") and entry ~= "No Loadouts"
			and not entry:match("^%-%-") and build:GetLoadoutByName(entry) then
			table.insert(names, entry)
		end
	end
	return names
end

local function activeLoadoutName()
	local ctl = build.controls.buildLoadouts
	if ctl and ctl.list and ctl.selIndex then
		local s = ctl.list[ctl.selIndex]
		if type(s) == "string" and build:GetLoadoutByName(s) then return s end
	end
	return nil
end

local function info()
	local skillSet = build.skillsTab.skillSets[build.skillsTab.activeSkillSetId]
	local names = loadoutNames()
	local loadouts = {}
	for _, n in ipairs(names) do table.insert(loadouts, { id = n, title = stripColors(n) }) end
	local groups = {}
	for i, g in ipairs(build.skillsTab.socketGroupList) do
		local active = g.displaySkillList and g.displaySkillList[1]
		local gems = {}
		for _, gem in ipairs(g.gemList) do
			if gem.gemData then
				table.insert(gems, { name = gem.gemData.name, level = gem.level, quality = gem.quality,
					support = gem.gemData.grantedEffect.support and true or false, enabled = gem.enabled ~= false })
			end
		end
		table.insert(groups, { index = i, label = stripColors(g.label), slot = g.slot, enabled = g.enabled ~= false,
			fullDPS = g.includeInFullDPS and true or false, main = (i == build.mainSocketGroup),
			activeSkill = active and active.activeEffect.grantedEffect.name or nil, gems = gems })
	end
	return {
		className = build.spec.curClassName,
		ascendancy = build.spec.curAscendClassName,
		level = build.characterLevel,
		mainSkill = mainSkillName(),
		loadouts = loadouts,
		activeLoadout = activeLoadoutName(),
		treeTitle = stripColors(build.spec.title),
		itemSetTitle = stripColors(build.itemsTab.activeItemSet and build.itemsTab.activeItemSet.title),
		skillSetTitle = stripColors(skillSet and skillSet.title),
		pointsUsed = build.spec:CountAllocNodes(),
		socketGroups = groups,
		stats = pick(build.calcsTab.mainOutput),
	}
end

local function nodeType(node)
	if node.isKeystone or node.type == "Keystone" then return "Keystone" end
	if node.isNotable or node.type == "Notable" then return "Notable" end
	return node.type or "Normal"
end

-------------------------------------------------------------------------------
-- API
-------------------------------------------------------------------------------
local API = {}

local function wrap(fn)
	return function(argsJson)
		local args = argsJson and #argsJson > 0 and json.decode(argsJson) or {}
		local ok, res = xpcall(function() return fn(args) end, debug.traceback)
		if ok then
			return json.encode({ ok = true, result = res })
		end
		return json.encode({ ok = false, error = tostring(res) })
	end
end

-- { xml, name? } -> info
API.load = wrap(function(a)
	main:SetMode("BUILD", false, a.name or "advisor", a.xml)
	runCallback("OnFrame")
	build = main.modes["BUILD"]
	if not build or not build.calcsTab or not build.calcsTab.mainOutput then
		error("build did not load")
	end
	return info()
end)

API.info = wrap(function() return info() end)

-- { loadout } -> info
API.setLoadout = wrap(function(a)
	local loadout = build:GetLoadoutByName(a.loadout)
	if not loadout then error("no loadout named " .. tostring(a.loadout)) end
	build:SetActiveLoadout(loadout)
	recalc()
	return info()
end)

-- { maxDist = 3, refunds = true, maxRefundPoints = 3 } -> { base, candidates }
API.passives = wrap(function(a)
	local maxDist = a.maxDist or 3
	local calcFunc, base = build.calcsTab:GetMiscCalculator()
	local out = { base = pick(base), candidates = {} }
	for id, node in pairs(build.spec.nodes) do
		if not node.alloc and node.path and node.pathDist and node.pathDist <= maxDist
			and node.modKey and node.modKey ~= "" and node.type ~= "Mastery"
			and node.type ~= "ClassStart" and node.type ~= "AscendClassStart" and not node.ascendancyName then
			local set, pathNames, ids = {}, {}, {}
			for _, n in ipairs(node.path) do
				set[n] = true
				table.insert(ids, n.id)
				if n ~= node then table.insert(pathNames, n.dn) end
			end
			local o = calcFunc({ addNodes = set })
			table.insert(out.candidates, {
				kind = "add", id = id, name = node.dn, nodeType = nodeType(node), points = #node.path,
				stats = pick(o), via = pathNames, text = node.sd, nodeIds = ids,
			})
		end
	end
	if a.refunds ~= false then
		local maxPts = a.maxRefundPoints or 3
		for id, node in pairs(build.spec.allocNodes) do
			if node.type ~= "ClassStart" and node.type ~= "AscendClassStart" and node.type ~= "Mastery"
				and not node.ascendancyName and node.depends and #node.depends >= 1 and #node.depends <= maxPts then
				local set, names, ids, blocked = {}, {}, {}, false
				for _, n in ipairs(node.depends) do
					if n.ascendancyName or n.type == "ClassStart" or n.type == "Mastery" then blocked = true end
					set[n] = true
					table.insert(ids, n.id)
					if n ~= node then table.insert(names, n.dn) end
				end
				if not blocked then
					local o = calcFunc({ removeNodes = set })
					table.insert(out.candidates, {
						kind = "refund", id = id, name = node.dn, nodeType = nodeType(node), points = #node.depends,
						stats = pick(o), via = names, text = node.sd, nodeIds = ids,
					})
				end
			end
		end
	end
	return out
end)

-- { combos = { {add = {nodeId...}, remove = {nodeId...}}, ... } } -> { base, results = {stats...} }
API.treeCombos = wrap(function(a)
	local calcFunc, base = build.calcsTab:GetMiscCalculator()
	local results = {}
	for _, c in ipairs(a.combos or {}) do
		local add, remove = {}, {}
		for _, id in ipairs(c.add or {}) do
			local n = build.spec.nodes[id]
			if n then add[n] = true end
		end
		for _, id in ipairs(c.remove or {}) do
			local n = build.spec.nodes[id]
			if n then remove[n] = true end
		end
		table.insert(results, pick(calcFunc({ addNodes = add, removeNodes = remove })))
	end
	return { base = pick(base), results = results }
end)

local function canSupportGroup(gemData, group)
	for _, activeSkill in ipairs(group.displaySkillList or {}) do
		if calcLib.canGrantedEffectSupportActiveSkill(gemData.grantedEffect, activeSkill) then return true end
	end
	return false
end

-- { groups = {index...} | nil, maxGroups = 3, exceptional = true } -> { base, groups = [...] }
-- For each examined socket group: the value of every current support (disable it),
-- and every compatible support swapped into the weakest support's place.
API.gems = wrap(function(a)
	local calcFunc, base = build.calcsTab:GetMiscCalculator()
	local list = build.skillsTab.socketGroupList
	local chosen = {}
	if a.groups then
		for _, i in ipairs(a.groups) do if list[i] then table.insert(chosen, i) end end
	else
		local seen = {}
		local function add(i)
			if list[i] and not seen[i] and list[i].enabled ~= false and list[i].displaySkillList
				and list[i].displaySkillList[1] then
				seen[i] = true; table.insert(chosen, i)
			end
		end
		add(build.mainSocketGroup)
		for i, g in ipairs(list) do if g.includeInFullDPS then add(i) end end
		while #chosen > (a.maxGroups or 3) do table.remove(chosen) end
	end

	local out = { base = pick(base), groups = {} }
	for _, gi in ipairs(chosen) do
		local group = list[gi]
		local gres = { index = gi, label = stripColors(group.label),
			activeSkill = group.displaySkillList[1].activeEffect.grantedEffect.name, current = {}, swaps = {} }
		local inGroup = {}
		for _, gem in ipairs(group.gemList) do if gem.gemData then inGroup[gem.gemData.id] = true end end

		-- Value of each current support: what we lose by disabling it.
		local weakest, weakestDps
		for slotIndex, gem in ipairs(group.gemList) do
			if gem.gemData and gem.gemData.grantedEffect.support and gem.enabled ~= false then
				gem.enabled = false
				local o = calcFunc()
				gem.enabled = true
				table.insert(gres.current, { slot = slotIndex, name = gem.gemData.name, level = gem.level,
					quality = gem.quality, without = pick(o) })
				local d = dpsOf(o)
				if not weakestDps or d > weakestDps then weakest, weakestDps = slotIndex, d end
			end
		end

		-- Try every compatible support in each support slot, recording only the best few per slot
		-- (the Python side ranks); this is the same in-place swap PoB's gem picker does.
		local candidates = {}
		for gemId, gemData in pairs(build.data.gems) do
			local ge = gemData.grantedEffect
			if ge.support and not ge.hideFromGemList and not ge.imbuedOnly and not ge.legacy
				and not inGroup[gemData.id]
				and (a.exceptional ~= false or not (gemData.tagString or ""):match("Exceptional"))
				and canSupportGroup(gemData, group) then
				table.insert(candidates, gemData)
			end
		end
		gres.candidateCount = #candidates
		local slots = a.allSlots and {} or { weakest }
		if a.allSlots then
			for _, c in ipairs(gres.current) do table.insert(slots, c.slot) end
		end
		for _, slotIndex in ipairs(slots) do
			local gem = group.gemList[slotIndex]
			local saved = { gemData = gem.gemData, level = gem.level, quality = gem.quality,
				skillId = gem.skillId, gemId = gem.gemId, nameSpec = gem.nameSpec, displayEffect = gem.displayEffect }
			for _, gemData in ipairs(candidates) do
				gem.gemData = gemData
				gem.level = build.skillsTab:ProcessGemLevel(gemData)
				gem.quality = 20
				gem.displayEffect = nil
				local o = calcFunc()
				table.insert(gres.swaps, { slot = slotIndex, replaces = saved.gemData.name, name = gemData.name,
					exceptional = (gemData.tagString or ""):match("Exceptional") and true or false,
					awakened = gemData.grantedEffect.plusVersionOf and true or false, level = gem.level,
					stats = pick(o) })
			end
			for k, v in pairs(saved) do gem[k] = v end
		end
		table.insert(out.groups, gres)
	end
	recalc()
	return out
end)

-- { uniques = { {name=...}, ... }, slots = {..} | nil } -> { base, candidates }
API.uniques = wrap(function(a)
	local calcFunc, base = build.calcsTab:GetMiscCalculator()
	local itemsTab = build.itemsTab
	local weaponTypeInfo = build.data.weaponTypeInfo
	local slots = {}
	for _, slot in ipairs(itemsTab.orderedSlots) do
		local name = slot.slotName
		if not slot.nodeId and not name:match("Swap") and not name:match("^Flask")
			and not name:match("Abyssal") and not slot.parentSlot then
			table.insert(slots, slot)
		end
	end
	local currentWeapon = itemsTab.items[itemsTab.activeItemSet["Weapon 1"].selItemId or 0]
	local currentOneHand = currentWeapon and currentWeapon.base and weaponTypeInfo[currentWeapon.base.type]
		and weaponTypeInfo[currentWeapon.base.type].oneHand

	local out = { base = pick(base), candidates = {}, missing = {} }
	for _, u in ipairs(a.uniques or {}) do
		local item = main.uniqueDB.list[u.name] or main.uniqueDB.byTitle[(u.name or ""):lower()]
		if not item then
			table.insert(out.missing, u.name)
		else
			for _, slot in ipairs(slots) do
				local sn = slot.slotName
				local ok = itemsTab:IsItemValidForSlot(item, sn)
				if ok and sn == "Weapon 1" and currentWeapon then
					local info = weaponTypeInfo[item.base.type]
					ok = info and (info.oneHand and true or false) == (currentOneHand and true or false)
				end
				if ok then
					local cur = itemsTab.items[itemsTab.activeItemSet[sn] and itemsTab.activeItemSet[sn].selItemId or 0]
					if not (cur and cur.title == item.title) then
						local o = calcFunc({ repSlotName = sn, repItem = item })
						table.insert(out.candidates, { name = item.title, base = item.baseName, slot = sn,
							replaces = cur and (cur.title or cur.name) or nil, stats = pick(o) })
					end
				end
			end
		end
	end
	return out
end)

return API
