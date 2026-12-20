from pathlib import Path

from theo.voice.voices import VoiceCatalog, _slim, split_friendly

RAW = [
    {"ShortName": "en-US-EmmaMultilingualNeural", "Locale": "en-US", "Gender": "Female",
     "FriendlyName": "Microsoft EmmaMultilingual Online (Natural) - English (United States)"},
    {"ShortName": "en-AU-WilliamNeural", "Locale": "en-AU", "Gender": "Male",
     "FriendlyName": "Microsoft William Online (Natural) - English (Australia)"},
    {"ShortName": "si-LK-ThiliniNeural", "Locale": "si-LK", "Gender": "Female",
     "FriendlyName": "Microsoft Thilini Online (Natural) - Sinhala (Sri Lanka)"},
    {"ShortName": "ta-LK-KumarNeural", "Locale": "ta-LK", "Gender": "Male",
     "FriendlyName": "Microsoft Kumar Online (Natural) - Tamil (Sri Lanka)"},
    {"ShortName": "zh-CN-XiaoxiaoNeural", "Locale": "zh-CN", "Gender": "Female",
     "FriendlyName": "Microsoft Xiaoxiao Online (Natural) - Chinese (Mainland)"},
]


def catalog(tmp_path: Path) -> VoiceCatalog:
    cat = VoiceCatalog(tmp_path / "none.json")
    cat.voices = [_slim(v) for v in RAW]
    return cat


def test_split_friendly():
    assert split_friendly("Microsoft X Online (Natural) - English (United States)", "en-US") == ("English", "United States")
    assert split_friendly("x - Chinese (Mainland)", "zh-CN") == ("Chinese", "China")
    assert split_friendly("x - Chinese (Mandarin, Simplified)", "zh-CN")[1] == "CN"
    assert split_friendly("garbage", "de-DE") == ("de", "DE")


def test_categories(tmp_path):
    cat = catalog(tmp_path)
    assert cat.genders() == ["Female", "Male"]
    assert "Sinhala" in cat.languages()
    assert cat.countries("English") == ["Australia", "United States"]
    assert cat.languages("Sri Lanka") == ["Sinhala", "Tamil"]


def test_search_filters(tmp_path):
    cat = catalog(tmp_path)
    assert [v["name"] for v in cat.search(gender="Male", language="English")] == ["en-AU-WilliamNeural"]
    assert [v["name"] for v in cat.search(country="Sri Lanka", gender="female")] == ["si-LK-ThiliniNeural"]
    assert len(cat.search(language="en")) == 2  # language code works too
    assert [v["name"] for v in cat.search(country="LK", language="ta")] == ["ta-LK-KumarNeural"]
    assert cat.search(country="Atlantis") == []


def test_old_cache_is_enriched(tmp_path):
    import json
    path = tmp_path / "cache.json"
    path.write_text(json.dumps([{"name": "si-LK-ThiliniNeural", "locale": "si-LK", "gender": "Female",
                                 "friendly": "Microsoft Thilini Online (Natural) - Sinhala (Sri Lanka)",
                                 "personalities": ""}]))
    cat = VoiceCatalog(path)
    assert cat.voices[0]["country"] == "Sri Lanka" and cat.voices[0]["language"] == "Sinhala"
