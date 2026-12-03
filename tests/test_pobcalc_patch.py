from poecraft.pobcalc.engine import patch_lua_source


def test_compound_assignment_becomes_plain_lua():
    assert patch_lua_source('\turl ..= "/" .. league') == '\turl = url .. ("/" .. league)'
    assert patch_lua_source("  count += 1") == "  count = count + (1)"
    assert patch_lua_source("a.b[i] -= x + y") == "a.b[i] = a.b[i] - (x + y)"


def test_trailing_comment_stays_outside_parentheses():
    assert patch_lua_source("n *= 2 -- double it") == "n = n * (2) -- double it"


def test_safe_navigation_is_dropped():
    assert patch_lua_source("x = (y)?.:lower()") == "x = (y):lower()"
    assert patch_lua_source("v = t?.field") == "v = t.field"


def test_ordinary_code_and_strings_untouched():
    for line in ["if a == b then", "x = y <= z", 'local s = "a?.b" .. c', "t[k] = v", "-- n += 1 in a comment"]:
        assert patch_lua_source(line) == line
