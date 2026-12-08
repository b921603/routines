"""12-08 修復回歸（零網路）：state 讀取重試；建頻失敗不得回退他頻。
python3 -m unittest tests/test_ob_routing_fix.py -v"""
import base64, json, os, sys, unittest
from unittest import mock
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "podcast"))
import account_alloc as A


class Resp:
    def __init__(self, code, body=None):
        self.status_code = code
        self._body = body
    def json(self):
        return self._body


def ok_body(state):
    return Resp(200, {"sha": "abc", "content": base64.b64encode(json.dumps(state).encode()).decode()})


class LoadRetryTests(unittest.TestCase):
    def test_transient_failure_then_success(self):
        seq = [Resp(503), ConnectionError("reset"), ok_body({"channels": {"x": {"acct": "main"}}})]
        with mock.patch.object(A, "_api", side_effect=seq) as api, \
             mock.patch.object(A.time, "sleep"), mock.patch.object(A, "log"):
            st, sha = A.load(token="t")
        self.assertIsNotNone(st)
        self.assertEqual(sha, "abc")
        self.assertEqual(st["channels"]["x"]["acct"], "main")
        self.assertEqual(api.call_count, 3)

    def test_persistent_failure_returns_none_after_3(self):
        with mock.patch.object(A, "_api", return_value=Resp(502)) as api, \
             mock.patch.object(A.time, "sleep"), mock.patch.object(A, "log"):
            st, sha = A.load(token="t")
        self.assertEqual((st, sha), (None, None))
        self.assertEqual(api.call_count, 3)

    def test_404_is_empty_state_not_failure(self):
        with mock.patch.object(A, "_api", return_value=Resp(404)) as api, \
             mock.patch.object(A.time, "sleep"), mock.patch.object(A, "log"):
            st, sha = A.load(token="t")
        self.assertIsNone(sha)
        self.assertEqual(st["channels"], {})
        self.assertEqual(api.call_count, 1)

    def test_no_token_no_network(self):
        with mock.patch.object(A, "_api") as api, mock.patch.object(A, "_token", return_value=""), \
             mock.patch.object(A, "log"):
            self.assertEqual(A.load(), (None, None))
        api.assert_not_called()


class ChannelForNumSourceTests(unittest.TestCase):
    """靜態守門：建頻失敗路徑不得以 `or cid` 回退到他頻（12-08 錯放 501+ 集事故的根因之一）。"""
    @classmethod
    def setUpClass(cls):
        here = os.path.join(os.path.dirname(__file__), "..", "podcast", "ob_update.py")
        with open(here, encoding="utf-8") as f:
            cls.src = f.read()

    def test_no_fallback_to_foreign_cid(self):
        start = self.src.index("def channel_for_num(")
        end = self.src.index("\n\n\n", start)
        body = self.src[start:end]
        self.assertNotIn("ncid or cid", body)
        self.assertIn("return ncid", body)

    def test_caller_skips_when_no_target(self):
        i = self.src.index("target = channel_for_num(")
        window = self.src[i:i + 400]
        self.assertIn("if not target:", window)
        self.assertIn("continue", window)


if __name__ == "__main__":
    unittest.main()
