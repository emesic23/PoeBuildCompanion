from poecraft.pob import decode_code, encode_code, parse_build, raw_url

XML = """<PathOfBuilding>
<Build level="97" className="Witch" ascendClassName="Necromancer"/>
<Tree activeSpec="1"><Spec><Sockets><Socket nodeId="61419" itemId="3"/></Sockets></Spec></Tree>
<Items activeItemSet="1">
<Item id="1">Rarity: RARE
Doom Song
Convoking Wand
Item Level: 82
Implicits: 0
+1 to Level of all Minion Skill Gems</Item>
<Item id="2">Rarity: NORMAL
Crested Tower Shield</Item>
<Item id="3">Rarity: RARE
Gloom Eye
Ghastly Eye Jewel
Implicits: 0
+40 to maximum Life</Item>
<ItemSet id="1"><Slot name="Weapon 1" itemId="1"/><Slot name="Weapon 2" itemId="0"/></ItemSet>
</Items>
</PathOfBuilding>"""


def test_code_roundtrip():
    assert decode_code(encode_code(XML)) == XML


def test_parse_build_finds_equipped_items_and_jewels():
    b = parse_build(decode_code(encode_code(XML)))
    assert b.summary == "Level 97 Necromancer"
    assert [i.id for i in b.equipped] == ["1", "3"]
    assert b.items["1"].slots == ["Weapon 1"]
    assert b.items["3"].slots == ["Jewel socket 61419"]
    assert b.items["1"].rarity == "RARE"


def test_raw_url():
    assert raw_url("https://pobb.in/jMtEGOXSgwPG") == "https://pobb.in/jMtEGOXSgwPG/raw"
    assert raw_url("https://pastebin.com/abc123") == "https://pastebin.com/raw/abc123"
