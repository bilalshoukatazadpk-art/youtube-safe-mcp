import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from youtube_safe_mcp import core
from youtube_safe_mcp.server import TOOL_NAMES


def test_no_dangerous_tools():
    banned = {"reply_to_comment", "post_comment", "update_video_details",
              "delete_video", "publish", "schedule"}
    assert not (set(TOOL_NAMES) & banned)
    assert "upload_private" in TOOL_NAMES


def test_upload_body_always_private(tmp_path=None):
    pkg = core.UploadPackage(Path("."), "Title", "Desc", ("a",), Path("v.mp4"), None)
    body = core.build_private_upload_body(pkg, synthetic_media=True)
    assert body["status"]["privacyStatus"] == "private"
    assert "publishAt" not in body["status"]
    assert body["snippet"]["categoryId"] == "27"  # Education default
    assert body["snippet"]["defaultLanguage"] == "en"  # English default


def test_category_and_language_configurable():
    pkg = core.UploadPackage(Path("."), "Title", "Desc", ("a",), Path("v.mp4"), None)
    old = {k: os.environ.get(k) for k in
           ("YOUTUBE_SAFE_CATEGORY_ID", "YOUTUBE_SAFE_LANGUAGE")}
    try:
        os.environ["YOUTUBE_SAFE_CATEGORY_ID"] = "24"  # Entertainment
        os.environ["YOUTUBE_SAFE_LANGUAGE"] = "ur"
        body = core.build_private_upload_body(pkg)
        assert body["snippet"]["categoryId"] == "24"
        assert body["snippet"]["defaultLanguage"] == "ur"
        assert body["status"]["privacyStatus"] == "private"
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_metadata_validation():
    core.validate_metadata("Ok", "Desc", ("tag",))
    for bad in [("x" * 101, "d", ()), ("a<b", "d", ())]:
        try:
            core.validate_metadata(*bad)
            raise AssertionError("should have raised")
        except core.UploadPackageError:
            pass


def test_retention_summary():
    s = core.summarize_retention([(0.0, 1.0), (0.1, 0.7), (0.5, 0.5), (1.0, 0.4)], 600)
    assert s["start"] == 1.0 and s["end"] == 0.4 and s["biggest_drops"]


if __name__ == "__main__":
    test_no_dangerous_tools()
    test_upload_body_always_private()
    test_category_and_language_configurable()
    test_metadata_validation()
    test_retention_summary()
    print("all tests passed")
