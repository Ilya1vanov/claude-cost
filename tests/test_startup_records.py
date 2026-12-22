"""Direct tests of the startup records reader: the only module that knows Claude Code's record
formats (#201). It takes one transcript attachment and returns what it loads."""
import json

import pytest

from claude_cost.startup_records import Item, read

SNAPSHOT_TOOLS = [
    {"name": "Bash", "description": "run it", "schema": {"name": "Bash", "description": "run it",
                                                          "input_schema": {"type": "object"}}},
    {"name": "mcp__fig__go", "server": "fig", "description": "d",
     "schema": {"name": "mcp__fig__go", "description": "d", "input_schema": {}}},
]


def test_the_system_prompt_is_one_item_of_its_blocks_together():
    items = read({"type": "prompt_snapshot", "systemPrompt": ["abc", "defg"]})
    assert items == [Item("system", "system prompt", "text", "front", 7, True)]


def test_a_tool_is_measured_by_its_schema_alone_as_compact_json():
    schema = SNAPSHOT_TOOLS[0]["schema"]
    items = read({"type": "prompt_snapshot", "systemPrompt": [], "tools": SNAPSHOT_TOOLS})
    bash = next(i for i in items if i.name == "Bash")
    assert bash == Item("tool", "Bash", "definition", "front",
                        len(json.dumps(schema, separators=(",", ":"), ensure_ascii=False)), True)


def test_non_ascii_characters_are_counted_once_not_escaped():
    tool = {"name": "T", "schema": {"name": "T", "description": "é→"}}
    [item] = [i for i in read({"type": "prompt_snapshot", "tools": [tool]}) if i.kind == "tool"]
    assert item.chars == len('{"name":"T","description":"é→"}')


def test_mcp_tools_are_not_built_in_tool_items_yet():
    items = read({"type": "prompt_snapshot", "systemPrompt": [], "tools": SNAPSHOT_TOOLS})
    assert [i.name for i in items if i.kind == "tool"] == ["Bash"]


def test_a_deferred_tool_is_its_name_and_the_rest_of_its_line_apart():
    items = read({"type": "deferred_tools_delta", "addedNames": ["WebFetch", "mcp__fig__go", "Bare"],
                  "addedLines": ["WebFetch: long text", "mcp__fig__go: d", "Bare"]})
    assert items == [Item("tool", "WebFetch", "deferred", "rest", len("WebFetch"), False),
                     Item("tool", "WebFetch", "deferred-line", "rest", len(": long text"), False),
                     Item("mcp", "fig", "deferred:go", "rest", len("mcp__fig__go"), False),
                     Item("mcp", "fig", "deferred-line:go", "rest", len(": d"), False),
                     Item("tool", "Bare", "deferred", "rest", len("Bare"), False)]


@pytest.mark.parametrize("lines", [None, [], ["WebFetch: text"], ["not the name", "Other: text"]])
def test_without_a_line_of_its_own_a_deferred_tool_is_its_name_alone(lines):
    att = {"type": "deferred_tools_delta", "addedNames": ["WebFetch", "Other"]}
    if lines is not None:
        att["addedLines"] = lines
    items = read(att)
    assert items[0] == Item("tool", "WebFetch", "deferred", "rest", len("WebFetch"), False)
    assert [i.part for i in items if i.name == "WebFetch"] == ["deferred"]


def test_a_tool_loaded_through_tool_search_still_counts_its_name():
    items = read({"type": "deferred_tools_delta", "addedNames": ["WebFetch"],
                  "surfacedNames": ["WebFetch"], "surfacedDefinitions": []})
    assert items == [Item("tool", "WebFetch", "deferred", "rest", len("WebFetch"), False)]


def test_records_that_are_not_startup_text_load_nothing():
    assert read({"type": "date"}) == []  # no text in it
    assert read({"type": "hook_success", "content": "x"}) == []
    assert read({"type": "mcp_instructions_delta", "addedNames": ["s"]}) == []  # a later ticket


def test_a_skill_keeps_its_whole_name_and_text_when_its_description_holds_dashes():
    items = read({"type": "skill_listing", "names": ["a:b", "a", "c"],
                  "content": "- a:b: desc\n- more: text\n- a: y\n- c"})
    assert [(i.name, i.chars) for i in items] == [
        ("a:b", len("- a:b: desc\n- more: text")), ("a", len("- a: y")), ("c", len("- c"))]


def test_a_skill_listing_without_names_takes_them_from_its_lines():
    items = read({"type": "skill_listing", "content": "- a:b: desc: more\n- c: x"})
    assert [i.name for i in items] == ["a:b", "c"]


def test_a_tool_without_an_mcp_name_is_a_built_in_tool_even_with_a_server():
    [item] = read({"type": "prompt_snapshot", "tools": [{"name": "Foo", "server": "x", "schema": {"name": "Foo"}}]})
    assert (item.kind, item.name, item.chars) == ("tool", "Foo", len('{"name":"Foo"}'))


def test_a_skill_listed_with_a_label_after_its_name_is_found():
    [item] = read({"type": "skill_listing", "names": ["ship"], "content": "- ship (go): Commit: push"})
    assert (item.name, item.chars) == ("ship", len("- ship (go): Commit: push"))


def test_an_mcp_name_without_a_tool_is_not_the_servers_instructions():
    assert read({"type": "deferred_tools_delta", "addedNames": ["mcp__srv__"]}) == []
    assert read({"type": "prompt_snapshot", "tools": [{"name": "mcp__srv__", "schema": {"name": "x"}}]}) == []
