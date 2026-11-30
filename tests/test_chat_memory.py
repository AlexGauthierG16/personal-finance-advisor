"""The chat memory lives in the browser. These tests run the real code from frontend/app.js
(the memory block and the two functions that clear the chat) in a JavaScript engine, with a
stand-in for the page. Skipped where there is neither Node nor macOS's JavaScriptCore."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = (Path(__file__).resolve().parent.parent / "frontend" / "app.js").read_text(encoding="utf-8")
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
ENGINE = shutil.which("node") or (JSC if os.path.exists(JSC) else None)

pytestmark = pytest.mark.skipif(ENGINE is None, reason="no JavaScript engine (Node or macOS jsc)")


def between(start, end):
    a = SCRIPT.index(start)
    return SCRIPT[a:SCRIPT.index(end, a)]


def run(steps, tmp_path):
    """Run `steps` (JavaScript that ends by setting `out`) after the real chat code."""
    page = """
var nodes = {};
function $(id) {
  if (!nodes[id]) nodes[id] = { disabled: false, value: "x", cleared: 0,
                                replaceChildren: function () { this.cleared += 1; } };
  return nodes[id];
}
var hasAnalysis = true, asking = true, chatGeneration = 0, out;
"""
    code = "\n".join([page, between("// ---- chat memory", "// ---- end chat memory"),
                      between("function clearChat()", "function modelText("), steps,
                      '(typeof print === "function" ? print : console.log)(JSON.stringify(out));'])
    path = tmp_path / "chat.js"
    path.write_text(code, encoding="utf-8")
    done = subprocess.run([ENGINE, str(path)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout)


FILL = """
"abcdefgh".split("").forEach(function (c) { chatMemory.add("q" + c, "a" + c, chatMemory.version); });
"""


def test_the_browser_keeps_the_last_six_turns(tmp_path):
    history = run(FILL + "out = chatMemory.history();", tmp_path)
    assert history == [{"question": "q" + c, "answer": "a" + c} for c in "cdefgh"]


def test_reset_my_data_clears_the_memory(tmp_path):
    out = run(FILL + """
resetChat();
out = { history: chatMemory.history(), analysed: hasAnalysis, log: $("chat-log").cleared };
""", tmp_path)
    assert out == {"history": [], "analysed": False, "log": 1}


def test_new_chat_clears_the_memory_but_keeps_the_analysis(tmp_path):
    out = run(FILL + """
clearChat();
out = { history: chatMemory.history(), analysed: hasAnalysis, log: $("chat-log").cleared,
        asking: asking, button: $("ask-btn").disabled, box: $("question").value };
""", tmp_path)
    assert out == {"history": [], "analysed": True, "log": 1, "asking": False, "button": False, "box": ""}


def test_a_late_answer_from_before_a_clear_is_not_remembered(tmp_path):
    out = run("""
var before = chatMemory.version;
chatMemory.clear();                       // New chat, Reset or a new analysis while waiting
chatMemory.add("old", "old", before);
chatMemory.add("new", "new", chatMemory.version);
out = chatMemory.history();
""", tmp_path)
    assert out == [{"question": "new", "answer": "new"}]
