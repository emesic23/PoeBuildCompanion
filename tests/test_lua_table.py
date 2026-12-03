from poecraft.lua_table import parse_assignments, parse_return_table


def test_return_table():
    t = parse_return_table('''-- comment
return {
    ["Life1"] = { type = "Prefix", "+(3-9) to maximum Life", level = 1, weightKey = { "ring", "default", }, weightVal = { 1000, 0 }, tradeHashes = { [123] = { "x" }, } },
}''')
    life = t["Life1"]
    assert life["type"] == "Prefix"
    assert life.items == ["+(3-9) to maximum Life"]
    assert life["weightKey"].items == ["ring", "default"]
    assert list(life["tradeHashes"].keyed) == [123]


def test_assignments():
    out = parse_assignments('local x = 1\nitemBases["A \\"B\\""] = {\n\ttags = { default = true, wand = true, },\n}\n', "itemBases")
    assert out['A "B"']["tags"]["wand"] is True
