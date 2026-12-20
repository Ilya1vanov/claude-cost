"""Direct tests of the startup records reader: the only module that knows Claude Code's record
formats (#201). It takes one transcript attachment and returns what it loads."""
import json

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


def test_a_deferred_built_in_tool_counts_only_its_name_from_the_record():
    items = read({"type": "deferred_tools_delta",
                  "addedNames": ["WebFetch", "mcp__fig__go"], "addedLines": ["WebFetch: long text", "x"]})
    assert items == [Item("tool", "WebFetch", "deferred", "rest", len("WebFetch"), False),
                     Item("mcp", "fig", "deferred:go", "rest", len("mcp__fig__go"), False)]


def test_a_tool_loaded_through_tool_search_still_counts_its_name():
    items = read({"type": "deferred_tools_delta", "addedNames": ["WebFetch"],
                  "surfacedNames": ["WebFetch"], "surfacedDefinitions": []})
    assert items == [Item("tool", "WebFetch", "deferred", "rest", len("WebFetch"), False)]


def test_records_that_are_not_startup_text_load_nothing():
    assert read({"type": "date"}) == []  # no text in it
    assert read({"type": "hook_success", "content": "x"}) == []
    assert read({"type": "mcp_instructions_delta", "addedNames": ["s"]}) == []  # a later ticket
