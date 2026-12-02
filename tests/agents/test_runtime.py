"""Offline acceptance checks for EXP-002 (no real network or model calls)."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("agent_runtime",
    Path(__file__).resolve().parents[2] / "scripts" / "agent-runtime.py")
rt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rt)


class Topic:
    self_id = 1

    def __init__(self):
        self.messages = []
        self.posts = []

    def read(self):
        return list(self.messages)

    def post(self, content):
        self.posts.append(content)
        self.messages.append({"id": len(self.posts), "sender_id": 1,
                              "sender_full_name": "Castor", "content": content})
        return len(self.posts)


class Model:
    def __init__(self, action="post", message="Une question utile.", hook=None):
        self.action, self.message, self.hook = action, message, hook
        self.payloads = []

    def decide(self, payload):
        self.payloads.append(payload)
        if self.hook:
            self.hook()
        return json.dumps({"action": self.action, "message": self.message,
                           "memory": "Une note."}), {"output_tokens": 9}


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.config = rt.load_config()
        self.now = 1000
        self.run = rt.new_run(self.now, "test")
        self.state = {"memory": "", "runs": {"test": self.run}}
        self.topic = Topic()
        self.saved = []

    def tick(self, model):
        return rt.tick(self.state, self.run, self.config, "castor", self.topic,
                       model, lambda: self.saved.append(json.loads(json.dumps(self.state))),
                       lambda: self.now)

    def test_initiative_without_message_or_mention(self):
        model = Model()
        self.assertEqual(self.tick(model), "post")
        self.assertEqual(len(self.topic.posts), 1)
        self.assertEqual(model.payloads[0]["conversation"], [])
        self.assertEqual(self.state["memory"], "Une note.")
        self.assertTrue(any(x["runs"]["test"]["pending"] for x in self.saved))

    def test_abstention_and_idle(self):
        model = Model("wait", "")
        self.assertEqual(self.tick(model), "wait")
        self.now += 30
        self.assertEqual(self.tick(model), "idle")
        self.assertEqual(len(model.payloads), 1)
        self.now += 180
        self.assertEqual(self.tick(model), "wait")
        self.assertEqual(self.topic.posts, [])

    def test_peer_message_wakes_before_periodic_tick(self):
        self.tick(Model("wait", ""))
        self.topic.messages.append({"id": 5, "sender_id": 2,
                                    "sender_full_name": "Chimere", "content": "Alternative ?"})
        self.now += 30
        self.assertEqual(self.tick(Model()), "post")

    def test_own_message_does_not_trigger_immediate_turn(self):
        self.tick(Model())
        self.now += 30
        self.assertEqual(self.tick(Model()), "idle")

    def test_stale_context_discards_post(self):
        def change():
            self.topic.messages.append({"id": 8, "sender_id": 2,
                                        "sender_full_name": "Chimere", "content": "New"})
        self.assertEqual(self.tick(Model(hook=change)), "stale")
        self.assertEqual(self.topic.posts, [])

    def test_call_budget_reserved_even_on_model_error(self):
        def fail():
            raise RuntimeError("model error")
        with self.assertRaises(RuntimeError):
            self.tick(Model(hook=fail))
        self.assertEqual(self.saved[-1]["runs"]["test"]["calls"], 1)

    def test_ambiguous_publish_is_not_replayed(self):
        def fail(content):
            raise RuntimeError("lost response")
        self.topic.post = fail
        with self.assertRaises(RuntimeError):
            self.tick(Model())
        self.assertTrue(self.saved[-1]["runs"]["test"]["pending"])
        self.assertEqual(self.tick(Model()), "stop")

    def test_expiry_blocks_post_even_after_inference(self):
        def expire():
            self.now += self.config["limits"]["duration_seconds"]
        self.assertEqual(self.tick(Model(hook=expire)), "expired")
        self.assertEqual(self.topic.posts, [])

    def test_budget_stops_work(self):
        self.run["calls"] = self.config["limits"]["max_calls"]
        self.assertEqual(self.tick(Model()), "stop")
        self.assertEqual(self.topic.posts, [])
        self.run["calls"] = 0
        self.run["posts"] = self.config["limits"]["max_posts"]
        self.assertEqual(self.tick(Model()), "stop")

    def test_model_cannot_select_tools_or_destination(self):
        for raw in ('{"action":"exec","message":"x","memory":""}',
                    '{"action":"post","message":"x","memory":"","topic":"private"}',
                    '{"action":"post","message":"@**all**","memory":""}',
                    '{"action":"wait","message":"x","memory":""}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                rt.validate_decision(raw)

    def test_state_saved_and_reloaded_without_resetting_budget(self):
        self.tick(Model("wait", ""))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            rt.save(path, self.state)
            restored = json.loads(path.read_text())
            self.assertEqual(restored["runs"]["test"]["calls"], 1)
            self.assertEqual(restored["memory"], "Une note.")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_context_is_bounded(self):
        messages = [{"id": i, "sender_id": 2, "sender_full_name": "Chimere",
                     "content": "x" * 10000} for i in range(30)]
        _, items = rt.bounded_context(messages, 1)
        self.assertLessEqual(len(json.dumps(items, ensure_ascii=False)), rt.MAX_CONTEXT_CHARS)
        self.assertEqual(items[-1]["id"], 29)


if __name__ == "__main__":
    unittest.main()
