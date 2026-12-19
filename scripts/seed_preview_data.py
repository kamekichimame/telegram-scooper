#!/usr/bin/env python3
"""
Seeds sample SQLite state.db and media files into a preview directory
so the Telegram-style WebUI can be inspected in a standalone preview container.
"""
import json
import os
import struct
import sys
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "downloader"))

if "dotenv" not in sys.modules:
    sys.modules["dotenv"] = SimpleNamespace(load_dotenv=lambda *a, **kw: False)

from db import (  # noqa: E402
    Database,
    ITEM_DOWNLOADED,
    ITEM_FAILED,
    ITEM_SUCCESS,
    STATUS_FAILED,
    STORAGE_LOCAL,
    STORAGE_RCLONE,
)


def make_png(width, height, rgb_top, rgb_bottom):
    """Generates a valid gradient PNG file using only Python stdlib."""
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter type 0
        t = y / max(1, height - 1)
        r = int(rgb_top[0] * (1 - t) + rgb_bottom[0] * t)
        g = int(rgb_top[1] * (1 - t) + rgb_bottom[1] * t)
        b = int(rgb_top[2] * (1 - t) + rgb_bottom[2] * t)
        row = bytes([r, g, b]) * width
        raw.extend(row)

    def chunk(tag, data):
        return (
            struct.pack("!I", len(data))
            + tag
            + data
            + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + chunk(b"IEND", b"")
    )


def make_wav(duration_sec=1.5, freq=440, sample_rate=16000):
    """Generates a short valid PCM WAV audio tone using stdlib."""
    import math

    n = int(duration_sec * sample_rate)
    samples = bytearray()
    for i in range(n):
        val = int(12000 * math.sin(2 * math.pi * freq * i / sample_rate))
        samples.extend(struct.pack("<h", val))
    data_size = len(samples)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        sample_rate * 2,
        2,
        16,
        b"data",
        data_size,
    )
    return header + bytes(samples)


class FakeMsg:
    def __init__(self, msg_id, text=None, grouped_id=None, date=None):
        self.id = msg_id
        self.message = text
        self.grouped_id = grouped_id
        self.date = date


def utf16_span(text, sub, start=0):
    """Computes Telegram-compatible UTF-16 (offset, length) for `sub` in `text`."""
    idx = text.index(sub, start)
    offset = len(text[:idx].encode("utf-16-le")) // 2
    length = len(sub.encode("utf-16-le")) // 2
    return offset, length


def seed(base_dir):
    base = Path(base_dir)
    state_dir = base / "state"
    dl_dir = base / "downloads"
    state_dir.mkdir(parents=True, exist_ok=True)
    dl_dir.mkdir(parents=True, exist_ok=True)

    # Remove old preview DB for clean seed
    db_file = state_dir / "state.db"
    for p in (db_file, Path(f"{db_file}-wal"), Path(f"{db_file}-shm")):
        if p.exists():
            p.unlink()

    files = {
        "000002520-@photo_daily_101_sunset.png": make_png(640, 360, (255, 118, 87), (64, 42, 118)),
        "000002521-@design_inspo_201_grid1.png": make_png(480, 480, (48, 162, 218), (24, 52, 92)),
        "000002522-@design_inspo_202_grid2.png": make_png(480, 480, (77, 205, 94), (20, 78, 66)),
        "000002523-@design_inspo_203_grid3.png": make_png(480, 480, (238, 122, 174), (88, 36, 98)),
        "000002524-@audio_notes_88_memo.wav": make_wav(1.5, 523),
        "000002525-@docs_hub_412_report.pdf": b"%PDF-1.4\n% Sample preview PDF\n",
    }
    for fname, content in files.items():
        (dl_dir / fname).write_bytes(content)

    db = Database(chat_id="me", state_dir=str(state_dir))
    db.connect()
    try:
        base_time = datetime(2026, 12, 18, 11, 30, tzinfo=timezone.utc)

        # 1. Single photo message with emoji, masked link, hashtags, mention, blockquote & spoiler
        cap1 = (
            "🌅 夕焼けのタイムラプス写真です ✨🇯🇵\n"
            "撮影メモ：渋谷スカイから 4K 撮影 📸\n"
            "カメラ設定: f/2.8 / ISO 100 / 1/60s\n"
            "参考ページ: 公式サイトはこちら (https://example.com/sunset)\n"
            "クレジット: @photo_daily\n"
            "ネタバレ注意: 次回は富士山から撮影予定です\n"
            "#夕焼け #タイムラプス #photography"
        )
        ents1 = []
        for t, sub, extra in [
            ("bold", "夕焼けのタイムラプス写真です", {}),
            ("blockquote", "撮影メモ：渋谷スカイから 4K 撮影 📸\nカメラ設定: f/2.8 / ISO 100 / 1/60s", {}),
            ("code", "f/2.8 / ISO 100 / 1/60s", {}),
            ("text_url", "公式サイトはこちら", {"url": "https://example.com/guide"}),
            ("url", "https://example.com/sunset", {}),
            ("mention", "@photo_daily", {}),
            ("spoiler", "次回は富士山から撮影予定です", {}),
            ("hashtag", "#夕焼け", {}),
            ("hashtag", "#タイムラプス", {}),
            ("hashtag", "#photography", {}),
        ]:
            o, l = utf16_span(cap1, sub)
            ents1.append({"t": t, "o": o, "l": l, **extra})

        m1 = FakeMsg(2520, text=cap1, date=base_time)
        db.upsert_seen(
            m1,
            "media",
            forward_from="Photo Daily (@photo_daily)",
            source_link="https://t.me/photo_daily/101",
            text_entities=json.dumps(ents1, ensure_ascii=False),
            now=base_time,
        )
        f1 = "000002520-@photo_daily_101_sunset.png"
        db.record_attempt(
            2520,
            [
                {
                    "source_message_id": 101,
                    "source_chat": "-100111",
                    "mime_type": "image/png",
                    "storage_type": STORAGE_LOCAL,
                    "remote_path": None,
                    "status": ITEM_SUCCESS,
                    "file_name": f1,
                    "file_size": len(files[f1]),
                    "error": None,
                }
            ],
            success=True,
            now=base_time,
        )

        # 2. 3-image Album (grouped_id = 9001)
        t2 = base_time + timedelta(hours=3)
        album_specs = [
            (
                2521,
                201,
                "000002521-@design_inspo_201_grid1.png",
                "🎨 UIカラーパレット案 3枚セット\n> 引用テキスト（エンティティ無しのフォールバック表示テスト）\n> 詳細: https://example.com/palette #UIデザイン #darkmode",
            ),
            (2522, 202, "000002522-@design_inspo_202_grid2.png", None),
            (2523, 203, "000002523-@design_inspo_203_grid3.png", None),
        ]
        for mid, smid, fname, cap in album_specs:
            m = FakeMsg(mid, text=cap, grouped_id=9001, date=t2)
            db.upsert_seen(
                m,
                "album",
                forward_from="Design Inspo (@design_inspo)",
                source_link=f"https://t.me/design_inspo/{smid}",
                now=t2,
            )
            db.record_attempt(
                mid,
                [
                    {
                        "source_message_id": smid,
                        "source_chat": "-100222",
                        "mime_type": "image/png",
                        "storage_type": STORAGE_LOCAL,
                        "remote_path": None,
                        "status": ITEM_SUCCESS,
                        "file_name": fname,
                        "file_size": len(files[fname]),
                        "error": None,
                    }
                ],
                success=True,
                now=t2,
            )

        # 3. URL-fetched message with original post caption (source_text) + audio + pdf
        t3 = base_time + timedelta(days=1, hours=1)
        m3 = FakeMsg(2524, text="https://t.me/audio_notes/88", date=t3)
        db.upsert_seen(
            m3,
            "url",
            forward_from="@audio_notes",
            source_link="https://t.me/audio_notes/88",
            now=t3,
        )
        f_wav = "000002524-@audio_notes_88_memo.wav"
        f_pdf = "000002525-@docs_hub_412_report.pdf"
        src_cap3 = (
            "🎙️ URL先の元投稿キャプション：テスト音声と資料PDFを添付しました。\n"
            "「引用ブロック：音声は 16kHz PCM で収録しています。詳細は https://example.com/notes を参照」\n"
            "担当: @audio_notes #音声メモ #PDF資料"
        )
        src_ents3 = []
        for t, sub, extra in [
            ("blockquote", "「引用ブロック：音声は 16kHz PCM で収録しています。詳細は https://example.com/notes を参照」", {}),
            ("url", "https://example.com/notes", {}),
            ("mention", "@audio_notes", {}),
            ("hashtag", "#音声メモ", {}),
            ("hashtag", "#PDF資料", {}),
        ]:
            o, l = utf16_span(src_cap3, sub)
            src_ents3.append({"t": t, "o": o, "l": l, **extra})
        src_ents3_json = json.dumps(src_ents3, ensure_ascii=False)

        db.record_attempt(
            2524,
            [
                {
                    "source_message_id": 88,
                    "source_chat": "-100333",
                    "source_text": src_cap3,
                    "source_entities": src_ents3_json,
                    "mime_type": "audio/wav",
                    "storage_type": STORAGE_LOCAL,
                    "remote_path": None,
                    "status": ITEM_SUCCESS,
                    "file_name": f_wav,
                    "file_size": len(files[f_wav]),
                    "error": None,
                },
                {
                    "source_message_id": 89,
                    "source_chat": "-100333",
                    "source_text": src_cap3,
                    "source_entities": src_ents3_json,
                    "mime_type": "application/pdf",
                    "storage_type": STORAGE_LOCAL,
                    "remote_path": None,
                    "status": ITEM_SUCCESS,
                    "file_name": f_pdf,
                    "file_size": len(files[f_pdf]),
                    "error": None,
                },
            ],
            success=True,
            now=t3,
        )

        # 4. Pending upload (downloaded to staging, waiting for rclone moveto)
        t4 = t3 + timedelta(minutes=25)
        m4 = FakeMsg(2526, text="大容量動画の暗号化転送テスト", date=t4)
        db.upsert_seen(
            m4,
            "media",
            forward_from="Video Archive (@video_archive)",
            source_link="https://t.me/video_archive/777",
            now=t4,
        )
        db.record_attempt(
            2526,
            [
                {
                    "source_message_id": 777,
                    "source_chat": "-100444",
                    "mime_type": "video/mp4",
                    "storage_type": STORAGE_RCLONE,
                    "remote_path": None,
                    "status": ITEM_DOWNLOADED,
                    "file_name": "000002526-@video_archive_777_clip.mp4",
                    "file_size": 154_200_000,
                    "error": "upload 000002526-@video_archive_777_clip.mp4 - temporary network timeout",
                }
            ],
            success=False,
            now=t4,
        )

        # 5. Failed message (retry button demo)
        t5 = t3 + timedelta(minutes=45)
        m5 = FakeMsg(2527, text="https://t.me/c/1987654321/42", date=t5)
        db.upsert_seen(
            m5,
            "url",
            forward_from="channel_1987654321",
            source_link="https://t.me/c/1987654321/42",
            now=t5,
        )
        db.record_attempt(
            2527,
            [
                {
                    "source_message_id": 42,
                    "source_chat": "-1001987654321",
                    "mime_type": "video/mp4",
                    "storage_type": STORAGE_RCLONE,
                    "remote_path": None,
                    "status": ITEM_FAILED,
                    "file_name": "000002527-channel_1987654321_42_movie.mp4",
                    "file_size": None,
                    "error": "message 42 - FloodWait (60s)",
                }
            ],
            success=False,
            now=t5,
        )
        db.mark_status(2527, STATUS_FAILED)
    finally:
        db.close()

    print(f"Seeded preview data into {base}")


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else str(REPO_ROOT / "test_data" / "preview")
    seed(target)
