#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests/test_thumb_compress.py — Unit tests for >2M thumbnail compression & cover repair."""
from __future__ import annotations

import io
import json
import os
import random
import sys
import tempfile
import unittest
from unittest import mock

try:
    from PIL import Image
except ImportError:
    Image = None

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (os.path.join(_ROOT, "podcast"), os.path.join(_ROOT, "jobs"), os.path.join(_ROOT, "lib")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import bulwark_update as BWK  # noqa: E402
import engine_kit as EK  # noqa: E402
import media_core as MC  # noqa: E402
import ob_update as OB  # noqa: E402
import repair_oversized_covers as RC  # noqa: E402


def _noisy_image_bytes(w: int, h: int, fmt: str = "PNG", mode: str = "RGB", seed: int = 42) -> bytes:
    """Create a deterministic high-entropy image that compresses heavily only at lower JPEG q / scale."""
    rng = random.Random(seed)
    channels = 4 if mode == "RGBA" else 3
    raw = bytes(rng.getrandbits(8) for _ in range(w * h * channels))
    im = Image.frombytes(mode, (w, h), raw)
    buf = io.BytesIO()
    if fmt.upper() == "JPEG":
        im.save(buf, "JPEG", quality=98, subsampling=0)
    else:
        im.save(buf, "PNG")
    return buf.getvalue()


class _Resp:
    def __init__(self, status_code: int = 200, text: str = ""):
        self.status_code = status_code
        self.text = text

    def json(self):
        return json.loads(self.text)


class ThumbCompressTests(unittest.TestCase):
    @unittest.skipIf(Image is None, "Pillow not installed")
    def test_passthrough_under_limit(self):
        small = _noisy_image_bytes(128, 128, fmt="PNG")
        self.assertLess(len(small), MC.MAX_THUMB_BYTES)
        out = MC.fit_thumb_bytes(small)
        self.assertIs(out, small)
        self.assertEqual(MC.fit_thumb_bytes(b""), b"")

    @unittest.skipIf(Image is None, "Pillow not installed")
    def test_compresses_oversized_png_close_to_ceiling(self):
        # 1600x1600 noisy PNG (~7.7 MB) -> binary-search quality lands close to 1_990_000 B ceiling
        big_png = _noisy_image_bytes(1600, 1600, fmt="PNG", seed=7)
        self.assertGreater(len(big_png), 2_097_152)
        out = MC.fit_thumb_bytes(big_png)
        self.assertLessEqual(len(out), MC.MAX_THUMB_BYTES)
        self.assertLess(len(out), 2_000_000)
        self.assertGreater(len(out), 1_800_000)
        im = Image.open(io.BytesIO(out))
        self.assertEqual(im.format, "JPEG")
        self.assertEqual(im.mode, "RGB")

    @unittest.skipIf(Image is None, "Pillow not installed")
    def test_compresses_oversized_rgba_and_resize_fallback(self):
        # Test RGBA flattening AND resize fallback under a tight ceiling
        rgba_png = _noisy_image_bytes(800, 800, fmt="PNG", mode="RGBA", seed=9)
        self.assertGreater(len(rgba_png), 400_000)
        out = MC.fit_thumb_bytes(rgba_png, max_bytes=250_000)
        self.assertLessEqual(len(out), 250_000)
        im = Image.open(io.BytesIO(out))
        self.assertEqual(im.format, "JPEG")
        self.assertEqual(im.mode, "RGB")
        self.assertLess(max(im.size), 800)

    @unittest.skipIf(Image is None, "Pillow not installed")
    def test_prepare_thumb_upload_normalizes_extension_and_mime(self):
        big_png = _noisy_image_bytes(1200, 1200, fmt="PNG", seed=11)
        fn, payload, mime = MC.prepare_thumb_upload("art.png", big_png, "image/png")
        self.assertEqual(fn, "art.jpg")
        self.assertEqual(mime, "image/jpeg")
        self.assertLessEqual(len(payload), MC.MAX_THUMB_BYTES)

    def test_corrupt_bytes_passthrough_gracefully(self):
        junk = b"not-an-image" * 200_000
        self.assertGreater(len(junk), MC.MAX_THUMB_BYTES)
        self.assertEqual(MC.fit_thumb_bytes(junk), junk)

    @unittest.skipIf(Image is None, "Pillow not installed")
    def test_media_client_upload_ting_file_auto_compresses_and_fast_fails_size(self):
        big_png = _noisy_image_bytes(1200, 1200, fmt="PNG", seed=13)
        cli = MC.MediaClient(cookie="EudicWebSession=ok")
        sent = {}

        def fake_req(method, url, **kw):
            sent["files"] = kw.get("files")
            return _Resp(200, '{"success":true,"fileId":"fid-ok"}')

        with mock.patch.object(cli, "req", side_effect=fake_req):
            fid = cli.upload_ting_file("thumb", "ep.png", big_png, "image/png")
        self.assertEqual(fid, "fid-ok")
        fname, data, mime = sent["files"]["file"]
        self.assertEqual(fname, "ep.jpg")
        self.assertEqual(mime, "image/jpeg")
        self.assertLessEqual(len(data), MC.MAX_THUMB_BYTES)

        # Non-retryable size rejection fast-fails in 1 attempt instead of 6
        calls = []
        with mock.patch.object(
            cli,
            "req",
            side_effect=lambda *a, **k: (calls.append(1), _Resp(200, '{"success":false,"error":"单张图图片大小不能超过 2 M，如果太大，请切割后上传"}'))[1],
        ), mock.patch.object(MC.time, "sleep") as m_sleep:
            self.assertIsNone(cli.upload_ting_file("thumb", "x.jpg", b"small", "image/jpeg"))
        self.assertEqual(len(calls), 1)
        m_sleep.assert_not_called()

    @unittest.skipIf(Image is None, "Pillow not installed")
    def test_ob_bulwark_engine_kit_upload_hooks_compress(self):
        big_png = _noisy_image_bytes(1200, 1200, fmt="PNG", seed=17)

        # ob_update.upload_thumb
        seen_ob = []
        with mock.patch.object(OB, "req", side_effect=lambda m, u, **k: (seen_ob.append(k["files"]["file"][1]), _Resp(200, '{"success":true,"fileId":"ob-fid"}'))[1]):
            self.assertEqual(OB.upload_thumb(big_png), "ob-fid")
        self.assertLessEqual(len(seen_ob[0]), MC.MAX_THUMB_BYTES)

        # bulwark_update.upload_thumb
        seen_bwk = []
        with mock.patch.object(BWK, "req", side_effect=lambda m, u, **k: (seen_bwk.append(k["files"]["file"][1]), _Resp(200, '{"success":true,"fileId":"bwk-fid"}'))[1]):
            self.assertEqual(BWK.upload_thumb(big_png), "bwk-fid")
        self.assertLessEqual(len(seen_bwk[0]), MC.MAX_THUMB_BYTES)

        # engine_kit.eudic_upload
        seen_ek = []
        with mock.patch.object(EK, "req", side_effect=lambda m, u, **k: (seen_ek.append(k["files"]["file"]), _Resp(200, '{"success":true,"fileId":"ek-fid"}'))[1]):
            self.assertEqual(EK.eudic_upload("thumb", "ep.png", big_png, "image/png"), "ek-fid")
        self.assertEqual(seen_ek[0][0], "ep.jpg")
        self.assertEqual(seen_ek[0][2], "image/jpeg")
        self.assertLessEqual(len(seen_ek[0][1]), MC.MAX_THUMB_BYTES)

    @unittest.skipIf(Image is None, "Pillow not installed")
    def test_repair_oversized_covers_preserves_metadata_and_respects_limit(self):
        big_png = _noisy_image_bytes(1200, 1200, fmt="PNG", seed=21)
        rss = """<rss><channel>
          <item>
            <title>428. Second Show (Part 2)</title>
            <guid>guid-2</guid>
            <pubDate>Tue, 12 Mar 2024 00:00:00 +0000</pubDate>
            <itunes:image href="https://cdn.example/img2.png"/>
          </item>
          <item>
            <title>427. First Show (Part 1)</title>
            <guid>guid-1</guid>
            <pubDate>Mon, 11 Mar 2024 00:00:00 +0000</pubDate>
            <itunes:image href="https://cdn.example/img1.png"/>
          </item>
        </channel></rss>"""

        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "state", "ships"), exist_ok=True)
            os.makedirs(os.path.join(td, "trail"), exist_ok=True)
            with open(os.path.join(td, "state", "ships", "demo.json"), "w", encoding="utf-8") as f:
                json.dump({"slug": "demo", "name": "Demo Show", "short": "Demo Show", "rss": "https://rss.example/feed", "assigned_acct": "fleet6591"}, f)
            with open(os.path.join(td, "trail", "demo_channels.json"), "w", encoding="utf-8") as f:
                json.dump([{"cid": "cid-1", "name": "Demo Show"}], f)
            with open(os.path.join(td, "trail", "done_demo.json"), "w", encoding="utf-8") as f:
                json.dump({
                    "guid-1": {"title": "2024-03-11 427. First Show (Part 1)"},
                    "guid-2": {"title": "2024-03-12 428. Second Show (Part 2)"},
                }, f)

            fake_cli = mock.MagicMock(spec=MC.MediaClient)
            fake_cli.list_channels.return_value = [{"Id": "cid-1", "Name": "Demo Show"}]
            fake_cli.list_channel_media.return_value = [
                {"mid": "m1a", "title": "2024-03-11 427. First Show (Part 1)（1/2）", "bare": False, "processing": False},
                {"mid": "m1b", "title": "2024-03-11 427. First Show (Part 1)（2/2）", "bare": False, "processing": False},
                {"mid": "m2", "title": "2024-03-12 428. Second Show (Part 2)", "bare": False, "processing": False},
            ]
            fake_cli.upload_ting_file.return_value = "fid-fresh"
            fake_cli.get_edit_page.side_effect = lambda cid, mid: {
                "title": f"Title-{mid}",
                "lrc": f"[00:01.00]LRC-{mid}",
                "desc": f"Desc-{mid}",
                "intros": f"<p>Intro-{mid}</p>",
                "thumb_data_src": "https://static/new.jpg",
            }
            posted = []
            fake_cli.upload_private_media.side_effect = lambda p, timeout=120: (posted.append(p), (True, '{"code":200,"msg":"保存成功"}'))[1]

            with mock.patch.object(RC.time, "sleep"):
                res = RC.repair_show_covers(
                    "demo",
                    min_bytes=2_000_000,
                    limit=1,
                    repo_root=td,
                    client=fake_cli,
                    rss_xml=rss,
                    size_map={"https://cdn.example/img1.png": 3_000_000, "https://cdn.example/img2.png": 3_500_000},
                    fetch_img_fn=lambda u: big_png,
                )

            self.assertEqual(res["episodes_repaired"], 1)
            self.assertEqual(res["parts_repaired"], 2)
            self.assertEqual(len(posted), 2)
            for p in posted:
                self.assertEqual(p["thumb"], "fid-fresh")
                self.assertEqual(p["needAISubtitle"], "false")
                self.assertEqual(p["needMachineTranslation"], "false")
                self.assertNotIn("media", p)
                self.assertIn("[00:01.00]LRC-", p["lrc"])
                self.assertIn("<p>Intro-", p["intros"])
            # Single fid reused across both parts of ep 1
            self.assertEqual(fake_cli.upload_ting_file.call_count, 1)


if __name__ == "__main__":
    unittest.main()
