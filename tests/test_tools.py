import asyncio
import os
import runpy
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langsmith import tracing_context


class ScriptedChatModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class ShellPermissionTests(unittest.TestCase):
    def invoke_tool(self, name: str, args: dict) -> ToolMessage:
        tool_call = AIMessage(
            content="",
            tool_calls=[{"name": name, "args": args, "id": "permission-test"}],
        )
        final_answer = AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "Answer",
                    "args": {"summary": "Test complete", "confidence": 1.0},
                    "id": "test-answer",
                }
            ],
        )
        model = ScriptedChatModel(responses=[tool_call, final_answer])

        with (
            tracing_context(enabled=False),
            patch("langchain.chat_models.init_chat_model", return_value=model),
        ):
            app = runpy.run_module("app.Agents.mainAgentbuilder", run_name="shell_permission_test")
            agent = app["_build_agent"](InMemorySaver(), app["Answer"])
            with patch("subprocess.Popen", side_effect=AssertionError("Host process started")) as spawn:
                result = asyncio.run(
                    agent.ainvoke(
                        {"messages": [HumanMessage(content="Test tool permissions")]},
                        config={"configurable": {"thread_id": "shell-permission-test"}},
                    )
                )
                spawn.assert_not_called()

        matching = [
            message
            for message in result["messages"]
            if isinstance(message, ToolMessage) and message.tool_call_id == "permission-test"
        ]
        self.assertEqual(len(matching), 1)
        return matching[0]

    def assert_execute_denied(self, reply: ToolMessage) -> None:
        self.assertEqual(reply.status, "error")
        self.assertIn("execute", reply.content.lower())
        self.assertRegex(reply.content.lower(), r"not available|not permitted|not allowed|invalid tool")

    def test_registered_tool_still_executes(self):
        reply = self.invoke_tool("compute", {"query": "(2+3)*4"})
        self.assertEqual(reply.status, "success")
        self.assertEqual(reply.content, "20")

    def test_shell_command_is_denied(self):
        reply = self.invoke_tool("execute", {"command": "echo shell-test"})
        self.assert_execute_denied(reply)

    def test_shell_cannot_read_host_path_outside_agent_state(self):
        with TemporaryDirectory() as temp_dir:
            protected_file = Path(temp_dir) / "outside.txt"
            marker = "synthetic-host-only-marker"
            protected_file.write_text(marker, encoding="utf-8")
            command = f'type "{protected_file}"' if os.name == "nt" else f'cat "{protected_file}"'
            reply = self.invoke_tool("execute", {"command": command})
            self.assert_execute_denied(reply)
            self.assertNotIn(marker, reply.content)


if __name__ == "__main__":
    unittest.main()
