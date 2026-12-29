"""Unit-тесты core.community_presets (v4.2.0): уровни пресетов, разбор текста
настроек Deck Verified, разрешение/лимит FPS, make_values и построение
пресетов из отчётов ShareDeck / Deck Verified (чистые функции, без сети)."""

from __future__ import annotations

import unittest

from steamdeck_manager.core.community_presets import (
    CommunityPreset,
    build_community_presets,
    level_from_preset_name,
    make_values,
    parse_fps_limit,
    parse_quality_settings_text,
    parse_resolution_percent,
)
from steamdeck_manager.core.fps import DVReport
from steamdeck_manager.core.game_settings import (
    _ALL_STATE_KEYS,
    _FRAME_LIMIT_KEY,
    _QUALITY_KEYS,
    _RAYTRACING_KEYS,
    _RESOLUTION_KEY,
    normalize_ue_values,
)

HOGWARTS_LOW_TEXT = (
    "GRAPHICS OPTIONS\n"
    "- POST PROCESS QUALITY: Low\n"
    "- TEXTURE QUALITY: Low\n"
    "- VIEW DISTANCE QUALITY: Low\n"
    "- SHADOW QUALITY: Low\n"
    "- EFFECTS QUALITY: Low\n"
    "- FOLIAGE QUALITY: Low\n"
    "- POPULATION QUALITY: Low\n"
    "- SKY QUALITY: Low\n"
    "- RAY TRACING: Off\n"
    "- GLOBAL QUALITY PRESET: Recommended\n"
    "- MATERIAL QUALITY: Low\n"
    "- FOG QUALITY: Low\n"
)


def _sd_report(
    report_id: int = 255,
    *,
    graphics: str = "Пресет: high\nРазрешение: 1280×800",
    frame_limit: str = "40fps",
    target_fps: str = "40 FPS",
    notes: str = "",
    tdp: str = "",
    url: str | None = None,
    device: str = "Valve Steam Deck LCD",
) -> DVReport:
    return DVReport(
        report_id=report_id,
        title="",
        url=url if url is not None else f"https://sharedeck.games/apps/271590#report_{report_id}",
        device=device,
        target_fps=target_fps,
        graphics_settings=graphics,
        frame_limit=frame_limit,
        tdp_limit=tdp,
        notes=notes,
        source="sharedeck",
    )


def _dv_report(
    report_id: int = 4003378369,
    *,
    graphics: str = HOGWARTS_LOW_TEXT,
    frame_limit: str = "40",
    target_fps: str = "30-39 FPS",
    device: str = "Valve Steam Deck OLED",
    notes: str = "",
    tdp: str = "10w",
    url: str | None = None,
) -> DVReport:
    return DVReport(
        report_id=report_id,
        title="",
        url=url if url is not None else f"https://example.com/report/{report_id}",
        device=device,
        target_fps=target_fps,
        graphics_settings=graphics,
        frame_limit=frame_limit,
        tdp_limit=tdp,
        notes=notes,
        source="deckverified",
    )


def _dv_text(**levels: str) -> str:
    """Собрать текст Deck Verified: _dv_text(Shadow="Low", Texture="High", ...)."""
    mapping = {
        "PostProcess": "POST PROCESS QUALITY",
        "Shadow": "SHADOW QUALITY",
        "Texture": "TEXTURE QUALITY",
        "ViewDistance": "VIEW DISTANCE QUALITY",
        "Effects": "EFFECTS QUALITY",
        "Foliage": "FOLIAGE QUALITY",
        "Shading": "SHADING QUALITY",
        "AntiAliasing": "ANTI ALIASING QUALITY",
        "Volumetrics": "VOLUMETRIC FOG QUALITY",
        "Sky": "SKY QUALITY",
        "Population": "POPULATION QUALITY",
        "Raytracing": "RAY TRACING",
    }
    lines = ["GRAPHICS OPTIONS"]
    for name, value in levels.items():
        lines.append(f"- {mapping[name]}: {value}")
    return "\n".join(lines) + "\n"


class TestLevelFromPresetName(unittest.TestCase):
    def test_levels(self) -> None:
        cases = {
            "low": 0,
            "LOW": 0,
            "lowest": 0,
            "minimum": 0,
            "off": 0,
            "Very Low": 0,
            "medium": 1,
            "med": 1,
            "Medium": 1,
            "high": 2,
            "  High  ": 2,
            "very high": 3,
            "Very High": 3,
            "veryhigh": 3,
            "very-high": 3,
            "epic": 3,
            "Epic": 3,
            "ultra": 4,
            "ULTRA": 4,
            "cinematic": 4,
            "maximum": 4,
            "max": 4,
            "Maximum": 4,
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(level_from_preset_name(name), expected)

    def test_unknown_and_empty(self) -> None:
        for name in ("", "   ", "default", "Default", "custom", "CUSTOM", "auto", "potato", None):
            with self.subTest(name=name):
                self.assertIsNone(level_from_preset_name(name))  # type: ignore[arg-type]


class TestParseQualitySettingsText(unittest.TestCase):
    def test_real_hogwarts_fragment(self) -> None:
        parsed = parse_quality_settings_text(HOGWARTS_LOW_TEXT)
        self.assertEqual(
            parsed,
            {
                "sg.PostProcessQuality": 0,
                "sg.TextureQuality": 0,
                "sg.ViewDistanceQuality": 0,
                "sg.ShadowQuality": 0,
                "sg.EffectsQuality": 0,
                "sg.FoliageQuality": 0,
                "sg.PopulationQuality": 0,
                "sg.SkyQuality": 0,
                "sg.RaytracingQuality": 0,
            },
        )
        # MATERIAL/FOG/GLOBAL PRESET не входят в известные ключи
        self.assertNotIn("sg.MaterialQuality", parsed)
        self.assertNotIn("sg.FogQuality", parsed)
        self.assertEqual(len(parsed), 9)

    def test_all_names_and_level_words(self) -> None:
        text = (
            "POST PROCESS QUALITY: Very High\n"
            "- SHADOWS: Medium\n"
            "- TEXTURES: Very Low\n"
            "- VIEW_DISTANCE QUALITY: Epic\n"
            "- EFFECTS QUALITY: Ultra\n"
            "- FOLIAGE QUALITY: Lowest\n"
            "- SHADING QUALITY: High\n"
            "- ANTI-ALIASING QUALITY: Off\n"
            "- VOLUMETRICS: Medium\n"
            "- SKY: Cinematic\n"
            "- CROWD: Maximum\n"
            "- RAY TRACING: High\n"
        )
        self.assertEqual(
            parse_quality_settings_text(text),
            {
                "sg.PostProcessQuality": 3,
                "sg.ShadowQuality": 1,
                "sg.TextureQuality": 0,
                "sg.ViewDistanceQuality": 3,
                "sg.EffectsQuality": 4,
                "sg.FoliageQuality": 0,
                "sg.ShadingQuality": 2,
                "sg.AntiAliasingQuality": 0,
                "sg.VolumetricsQuality": 1,
                "sg.SkyQuality": 4,
                "sg.PopulationQuality": 4,
                "sg.RaytracingQuality": 2,
            },
        )

    def test_alternate_names(self) -> None:
        text = (
            "AA: High; ANTIALIASING QUALITY: Low · VOLUMETRIC: Epic, "
            "VOLUMETRIC FOG: Low - POPULATION: Medium; RAYTRACING: Ultra"
        )
        parsed = parse_quality_settings_text(text)
        self.assertEqual(parsed["sg.AntiAliasingQuality"], 2)  # первое (AA: High)
        self.assertEqual(parsed["sg.VolumetricsQuality"], 3)   # первое (VOLUMETRIC: Epic)
        self.assertEqual(parsed["sg.PopulationQuality"], 1)
        self.assertEqual(parsed["sg.RaytracingQuality"], 4)

    def test_separators(self) -> None:
        text = (
            "SHADOW QUALITY: High · TEXTURE QUALITY: Low; EFFECTS QUALITY: Medium, "
            "FOLIAGE QUALITY: Ultra - SKY QUALITY: High"
        )
        parsed = parse_quality_settings_text(text)
        self.assertEqual(parsed["sg.ShadowQuality"], 2)
        self.assertEqual(parsed["sg.TextureQuality"], 0)
        self.assertEqual(parsed["sg.EffectsQuality"], 1)
        self.assertEqual(parsed["sg.FoliageQuality"], 4)
        self.assertEqual(parsed["sg.SkyQuality"], 2)

    def test_conflict_first_wins(self) -> None:
        text = (
            "SHADOW QUALITY: High\n"
            "SHADOW QUALITY: Low\n"
            "AA: High\n"
            "ANTI ALIASING QUALITY: Low\n"
        )
        parsed = parse_quality_settings_text(text)
        self.assertEqual(parsed["sg.ShadowQuality"], 2)
        self.assertEqual(parsed["sg.AntiAliasingQuality"], 2)

    def test_unrecognized_values_and_garbage(self) -> None:
        for text in (
            "",
            "   \n ",
            None,
            123,
            "GRAPHICS OPTIONS",
            "SHADOW QUALITY: Recommended",
            "SHADOW QUALITY: ???",
            "SHADOW QUALITY:",
            "GLOBAL QUALITY PRESET: Recommended",
            "MATERIAL QUALITY: High",
            "FOG QUALITY: Low",
            "TEXTURE QUALITY: High extra words here",
        ):
            with self.subTest(text=text):
                parsed = parse_quality_settings_text(text)  # type: ignore[arg-type]
                if isinstance(text, str) and text.startswith("TEXTURE QUALITY: High extra"):
                    # значение с лишними словами не распознаётся как уровень
                    self.assertEqual(parsed, {})
                else:
                    self.assertEqual(parsed, {})


class TestParseResolutionPercent(unittest.TestCase):
    def test_resolution_and_scale(self) -> None:
        self.assertEqual(parse_resolution_percent("Resolution: 800x450"), 62.5)
        self.assertEqual(parse_resolution_percent("800×450"), 62.5)
        self.assertEqual(parse_resolution_percent("800 x 450"), 62.5)
        self.assertEqual(parse_resolution_percent("Resolution: 1280x800"), 100.0)
        self.assertEqual(parse_resolution_percent("1280x800"), 100.0)
        self.assertEqual(parse_resolution_percent("1920x1080"), 150.0)
        self.assertEqual(parse_resolution_percent("2560x1440"), 200.0)
        self.assertEqual(parse_resolution_percent("320x180"), 25.0)
        self.assertEqual(parse_resolution_percent("Resolution Scale: 66%"), 66.0)
        self.assertEqual(parse_resolution_percent("Resolution scale: 66"), 66.0)
        self.assertEqual(parse_resolution_percent("resolution scale: 66,5%"), 66.5)
        self.assertEqual(parse_resolution_percent("RESOLUTION SCALE: 100 %"), 100.0)
        # явный Resolution Scale приоритетнее WxH в том же тексте
        self.assertEqual(
            parse_resolution_percent("Resolution: 1920x1080\nResolution Scale: 66%"),
            66.0,
        )
        # проценты с Resolution: 66%
        self.assertEqual(parse_resolution_percent("Resolution: 66%"), 66.0)

    def test_none_out_of_range_and_garbage(self) -> None:
        for text in (
            "",
            "   ",
            None,
            42,
            "Default",
            "Resolution: Default",
            "garbage",
            "Resolution scale: 10%",
            "Resolution scale: 250%",
            "3840x2160",   # 300 % > 200
            "100x100",     # 7.8 % < 25
            "800x",        # неполное разрешение
        ):
            with self.subTest(text=text):
                self.assertIsNone(parse_resolution_percent(text))  # type: ignore[arg-type]


class TestParseFpsLimit(unittest.TestCase):
    def test_values(self) -> None:
        self.assertEqual(parse_fps_limit("40fps"), 40.0)
        self.assertEqual(parse_fps_limit("40 FPS"), 40.0)
        self.assertEqual(parse_fps_limit("40 fps"), 40.0)
        self.assertEqual(parse_fps_limit("60"), 60.0)
        self.assertEqual(parse_fps_limit("45.5fps"), 45.5)
        self.assertEqual(parse_fps_limit(" 30fps "), 30.0)
        self.assertEqual(parse_fps_limit("0"), 0.0)
        self.assertEqual(parse_fps_limit("none"), 0.0)
        self.assertEqual(parse_fps_limit("None"), 0.0)
        self.assertEqual(parse_fps_limit(""), 0.0)
        self.assertEqual(parse_fps_limit("   "), 0.0)
        self.assertEqual(parse_fps_limit(None), 0.0)  # type: ignore[arg-type]

    def test_none_for_range_and_garbage(self) -> None:
        for value in (
            "30-45fps",
            "30–45 FPS",
            "30-45",
            "abc",
            "-5fps",
            "40fps avg",
            "fps",
            "~40fps",
        ):
            with self.subTest(value=value):
                self.assertIsNone(parse_fps_limit(value))


class TestMakeValues(unittest.TestCase):
    def test_full_set_canonical(self) -> None:
        values = make_values(2, 66.0, 60.0)
        self.assertEqual(len(values), 18)
        self.assertEqual(list(values.keys()), list(_ALL_STATE_KEYS))
        self.assertEqual(values[_RESOLUTION_KEY], "66.000000")
        for key in _QUALITY_KEYS:
            self.assertEqual(values[key], "2", key)
        for key in _RAYTRACING_KEYS:
            self.assertEqual(values[key], "0", key)
        self.assertEqual(values["bUseVSync"], "False")
        self.assertEqual(values["bUseDynamicResolution"], "False")
        self.assertEqual(values[_FRAME_LIMIT_KEY], "60.000000")
        # канонический набор проходит normalize_ue_values без изменений
        self.assertEqual(normalize_ue_values(values), values)

    def test_defaults_levels_and_raytracing(self) -> None:
        default = make_values(4)
        self.assertEqual(default[_RESOLUTION_KEY], "100.000000")
        self.assertEqual(default[_FRAME_LIMIT_KEY], "0.000000")
        for key in _QUALITY_KEYS:
            self.assertEqual(default[key], "4")
        for key in _RAYTRACING_KEYS:
            self.assertEqual(default[key], "0")

        rt4 = make_values(4, 100.0, 60.0, raytracing=True)
        for key in _RAYTRACING_KEYS:
            self.assertEqual(rt4[key], "4")
        self.assertEqual(rt4[_FRAME_LIMIT_KEY], "60.000000")

        rt3 = make_values(3, raytracing=True)
        for key in _RAYTRACING_KEYS:
            self.assertEqual(rt3[key], "3")

        # raytracing=True и уровень 0 → RT «1» (диапазон 1..4), качества 0
        rt0 = make_values(0, 50.0, 40.0, raytracing=True)
        for key in _QUALITY_KEYS:
            self.assertEqual(rt0[key], "0")
        for key in _RAYTRACING_KEYS:
            self.assertEqual(rt0[key], "1")
        self.assertEqual(rt0[_RESOLUTION_KEY], "50.000000")
        self.assertEqual(rt0[_FRAME_LIMIT_KEY], "40.000000")
        self.assertEqual(normalize_ue_values(rt0), rt0)

        fractional = make_values(1, 62.5, 30.5)
        self.assertEqual(fractional[_RESOLUTION_KEY], "62.500000")
        self.assertEqual(fractional[_FRAME_LIMIT_KEY], "30.500000")
        self.assertEqual(fractional[_QUALITY_KEYS[0]], "1")


class TestBuildCommunityPresets(unittest.TestCase):
    def test_sharedeck_grouping_titles_subtitles_values_and_sort(self) -> None:
        long_note = "N" * 250
        reports = [
            _sd_report(
                1067,
                graphics="Пресет: high\nРазрешение: 1280×800",
                frame_limit="60fps",
                target_fps="60 FPS",
                tdp="15w",
                notes="60 fps note",
            ),
            _sd_report(
                669,
                graphics="Пресет: medium\nРазрешение: 1280×800",
                frame_limit="40fps",
                target_fps="36 FPS",
                tdp="8w",
                notes="medium note",
            ),
            _sd_report(
                255,
                graphics="Пресет: high\nРазрешение: 1280×800",
                frame_limit="40fps",
                target_fps="40 FPS",
                notes="",  # первое непустое возьмётся из второго отчёта
                tdp="",    # TDP берётся из второго отчёта (10w)
            ),
            _sd_report(
                254,
                graphics="Пресет: high\nРазрешение: 1280×800",
                frame_limit="40fps",
                target_fps="40 FPS",
                notes=long_note,
                tdp="10w",
            ),
            # пропускаются: custom/default/неизвестный/без пресета/пустой
            _sd_report(1, graphics="Пресет: custom\nРазрешение: 1280×800"),
            _sd_report(2, graphics="Пресет: default\nРазрешение: 1280×800"),
            _sd_report(3, graphics="Пресет: potato\nРазрешение: 1280×800"),
            _sd_report(4, graphics="Разрешение: 1280×800"),
            _sd_report(5, graphics=""),
        ]
        presets = build_community_presets(reports, appid="271590")
        self.assertEqual(len(presets), 3)
        self.assertTrue(all(isinstance(p, CommunityPreset) for p in presets))
        self.assertEqual([p.id for p in presets], [
            "sharedeck:high:100:40",
            "sharedeck:high:100:60",
            "sharedeck:medium:100:40",
        ])
        self.assertEqual([p.reports_count for p in presets], [2, 1, 1])
        self.assertTrue(all(p.source == "sharedeck" for p in presets))

        first = presets[0]
        self.assertEqual(first.title, "High · 1280×800 · лимит 40 FPS")
        self.assertEqual(first.subtitle, "ShareDeck · 2 отчёта · ~40 FPS · TDP 10 Вт")
        self.assertEqual(first.values, make_values(2, 100.0, 40.0))
        self.assertEqual(first.target_fps, "40 FPS")
        self.assertEqual(first.graphics_preset, "high")
        self.assertEqual(first.report_url, "https://sharedeck.games/apps/271590#report_255")
        self.assertEqual(first.report_id, 255)
        self.assertEqual(first.level, 2)
        self.assertLessEqual(len(first.notes), 200)
        self.assertTrue(first.notes.endswith("…"))
        self.assertTrue(first.notes.startswith("N" * 10))

        second = presets[1]
        self.assertEqual(second.title, "High · 1280×800 · лимит 60 FPS")
        self.assertEqual(second.subtitle, "ShareDeck · 1 отчёт · ~60 FPS · TDP 15 Вт")
        self.assertEqual(second.values[_FRAME_LIMIT_KEY], "60.000000")
        self.assertEqual(second.report_id, 1067)
        self.assertEqual(second.notes, "60 fps note")

        third = presets[2]
        self.assertEqual(third.title, "Medium · 1280×800 · лимит 40 FPS")
        self.assertEqual(third.subtitle, "ShareDeck · 1 отчёт · ~36 FPS · TDP 8 Вт")
        self.assertEqual(third.values, make_values(1, 100.0, 40.0))
        self.assertEqual(third.graphics_preset, "medium")
        self.assertEqual(third.level, 1)
        self.assertEqual(third.target_fps, "36 FPS")

    def test_sharedeck_resolution_fallback_and_no_limit(self) -> None:
        # нет строки «Разрешение» → 100% → 1280×800; limit none → без лимита
        reports = [
            _sd_report(
                1,
                graphics="Пресет: low",
                frame_limit="none",
                target_fps="30 FPS",
                notes="",
                tdp="",
            ),
            # разрешение из отчёта (80% → 1024×640), id с round(80)
            _sd_report(
                2,
                graphics="Пресет: high\nРазрешение: 1024×640",
                frame_limit="30-45fps",  # None → 0.0
                target_fps="45 FPS",
            ),
            # простое число % в строке пресета / нестандартное разрешение
            _sd_report(
                3,
                graphics="Пресет: medium\nРазрешение: 1280x720",  # x → ×
                frame_limit="45fps",
                target_fps="45 FPS",
            ),
        ]
        presets = build_community_presets(reports, appid="271590")
        by_id = {p.id: p for p in presets}
        self.assertIn("sharedeck:low:100:0", by_id)
        low = by_id["sharedeck:low:100:0"]
        self.assertEqual(low.title, "Low · 1280×800 · без лимита")
        self.assertEqual(low.subtitle, "ShareDeck · 1 отчёт · ~30 FPS")
        self.assertEqual(low.values, make_values(0, 100.0, 0.0))
        self.assertEqual(low.target_fps, "30 FPS")
        self.assertEqual(low.level, 0)

        self.assertIn("sharedeck:high:80:0", by_id)
        high = by_id["sharedeck:high:80:0"]
        self.assertEqual(high.title, "High · 1024×640 · без лимита")
        self.assertEqual(high.values[_RESOLUTION_KEY], "80.000000")
        self.assertEqual(high.values[_FRAME_LIMIT_KEY], "0.000000")
        self.assertEqual(high.values[_QUALITY_KEYS[0]], "2")
        self.assertEqual(high.graphics_preset, "high")
        self.assertEqual(high.level, 2)

        self.assertIn("sharedeck:medium:100:45", by_id)
        med = by_id["sharedeck:medium:100:45"]
        self.assertEqual(med.title, "Medium · 1280×720 · лимит 45 FPS")
        self.assertEqual(med.values[_FRAME_LIMIT_KEY], "45.000000")

    def test_sharedeck_pluralization_and_note_truncation(self) -> None:
        for count, expected_word in ((1, "отчёт"), (2, "отчёта"), (5, "отчётов"), (11, "отчётов"), (21, "отчёт")):
            reports = [
                _sd_report(100 + i, notes="x" * 300, target_fps="40 FPS")
                for i in range(count)
            ]
            presets = build_community_presets(reports)
            self.assertEqual(len(presets), 1)
            self.assertEqual(presets[0].reports_count, count)
            self.assertTrue(
                presets[0].subtitle.startswith(f"ShareDeck · {count} {expected_word} · ~40 FPS"),
                presets[0].subtitle,
            )
            self.assertLessEqual(len(presets[0].notes), 200)
            self.assertTrue(presets[0].notes.endswith("…"))

    def test_deck_verified_low_and_ultra(self) -> None:
        low_text = HOGWARTS_LOW_TEXT
        ultra_fields = {name: "Ultra" for name in (
            "PostProcess", "Shadow", "Texture", "ViewDistance", "Effects",
            "Foliage", "Shading", "AntiAliasing", "Volumetrics", "Sky", "Population",
        )}
        ultra_fields["Raytracing"] = "High"
        ultra_text = _dv_text(**ultra_fields)
        notes = "Long note " * 40
        reports = [
            _dv_report(4003378369, graphics=low_text, frame_limit="40", target_fps="30-39 FPS", device="Valve Steam Deck OLED", notes=notes, tdp="10w"),
            _dv_report(3625410732, graphics=ultra_text, frame_limit="60", target_fps="60+ FPS", device="Valve Steam Deck OLED", notes="", tdp=""),
        ]
        presets = build_community_presets(reports)
        self.assertEqual(len(presets), 2)
        self.assertEqual([p.id for p in presets], ["deckverified:4003378369", "deckverified:3625410732"])
        self.assertTrue(all(p.source == "deckverified" for p in presets))

        low = presets[0]
        self.assertEqual(low.level, 0)
        self.assertEqual(low.graphics_preset, "low")
        self.assertEqual(low.title, "Низкие настройки · лимит 40 FPS")
        self.assertEqual(low.subtitle, "Deck Verified · Valve Steam Deck OLED · 30-39 FPS · TDP 10 Вт")
        self.assertEqual(low.values, make_values(0, 100.0, 40.0))
        for key in _QUALITY_KEYS:
            self.assertEqual(low.values[key], "0", key)
        for key in _RAYTRACING_KEYS:
            self.assertEqual(low.values[key], "0", key)
        self.assertEqual(low.values[_RESOLUTION_KEY], "100.000000")
        self.assertEqual(low.values[_FRAME_LIMIT_KEY], "40.000000")
        self.assertEqual(low.values["bUseVSync"], "False")
        self.assertEqual(low.values["bUseDynamicResolution"], "False")
        self.assertEqual(low.target_fps, "30-39 FPS")
        self.assertEqual(low.report_url, "https://example.com/report/4003378369")
        self.assertEqual(low.report_id, 4003378369)
        self.assertEqual(low.reports_count, 1)
        self.assertLessEqual(len(low.notes), 200)
        self.assertTrue(low.notes.endswith("…"))

        ultra = presets[1]
        self.assertEqual(ultra.level, 4)
        self.assertEqual(ultra.graphics_preset, "ultra")
        self.assertEqual(ultra.title, "Максимальные настройки · лимит 60 FPS")
        self.assertEqual(ultra.subtitle, "Deck Verified · Valve Steam Deck OLED · 60+ FPS")
        self.assertEqual(ultra.values, make_values(4, 100.0, 60.0, raytracing=True))
        for key in _QUALITY_KEYS:
            self.assertEqual(ultra.values[key], "4", key)
        for key in _RAYTRACING_KEYS:
            self.assertEqual(ultra.values[key], "4", key)
        self.assertEqual(ultra.values[_FRAME_LIMIT_KEY], "60.000000")
        self.assertEqual(ultra.notes, "")

    def test_deck_verified_mixed_and_explicit_preset(self) -> None:
        # 6 Low + 2 High → мода Low, level=-1 (смешанные), values = уровень 0
        mixed_text = _dv_text(
            PostProcess="Low", Texture="Low", ViewDistance="Low",
            Shadow="Low", Effects="Low", Foliage="Low",
            Sky="High", Population="High", Raytracing="Off",
        )
        mixed = build_community_presets([
            _dv_report(1, graphics=mixed_text, frame_limit="none", target_fps="40 FPS", device="Valve Steam Deck LCD", tdp="")
        ])
        self.assertEqual(len(mixed), 1)
        p = mixed[0]
        self.assertEqual(p.level, -1)
        self.assertEqual(p.graphics_preset, "low")
        self.assertEqual(p.title, "Смешанные настройки · без лимита")
        self.assertEqual(p.subtitle, "Deck Verified · Valve Steam Deck LCD · 40 FPS")
        self.assertEqual(p.values, make_values(0, 100.0, 0.0))
        for key in _QUALITY_KEYS:
            self.assertEqual(p.values[key], "0", key)

        # явный пресет в тексте используется для недостающих качеств:
        # 4 Low + 1 High распознаны, «Graphics Preset: Ultra» → 6 недостающих Ultra
        # → большинство Ultra (4), level=-1 (распознанные не все равны)
        explicit_text = (
            "GRAPHICS OPTIONS\n"
            "- SHADOW QUALITY: Low\n"
            "- TEXTURE QUALITY: Low\n"
            "- POST PROCESS QUALITY: Low\n"
            "- EFFECTS QUALITY: Low\n"
            "- SKY QUALITY: High\n"
            "- Graphics Preset: Ultra\n"
        )
        explicit = build_community_presets([
            _dv_report(2, graphics=explicit_text, frame_limit="60", target_fps="60+ FPS", tdp="")
        ])
        self.assertEqual(len(explicit), 1)
        e = explicit[0]
        self.assertEqual(e.level, -1)
        self.assertEqual(e.graphics_preset, "ultra")
        self.assertEqual(e.title, "Смешанные настройки · лимит 60 FPS")
        self.assertEqual(e.values, make_values(4, 100.0, 60.0))
        for key in _QUALITY_KEYS:
            self.assertEqual(e.values[key], "4", key)

    def test_deck_verified_resolution_from_text_and_rt_disabled_keeps_values(self) -> None:
        text = (
            "GRAPHICS OPTIONS\n"
            "- SHADOW QUALITY: Medium\n"
            "- TEXTURE QUALITY: Medium\n"
            "- EFFECTS QUALITY: Medium\n"
            "- FOLIAGE QUALITY: Medium\n"
            "- Resolution Scale: 66%\n"
        )
        presets = build_community_presets([
            _dv_report(77, graphics=text, frame_limit="45fps", target_fps="40 FPS", tdp="8w")
        ])
        self.assertEqual(len(presets), 1)
        p = presets[0]
        self.assertEqual(p.level, 1)
        self.assertEqual(p.graphics_preset, "medium")
        self.assertEqual(p.title, "Средние настройки · лимит 45 FPS")
        self.assertEqual(
            p.subtitle,
            "Deck Verified · Valve Steam Deck OLED · 40 FPS · TDP 8 Вт",
        )
        self.assertEqual(p.values, make_values(1, 66.0, 45.0))
        self.assertEqual(p.values[_RESOLUTION_KEY], "66.000000")
        self.assertEqual(p.values[_FRAME_LIMIT_KEY], "45.000000")
        for key in _RAYTRACING_KEYS:
            self.assertEqual(p.values[key], "0", key)

    def test_deck_verified_skips_too_few_keys_and_garbage(self) -> None:
        few_keys = _dv_text(Shadow="Low", Texture="Low", Effects="Low")  # 3 < 4
        four_keys = _dv_text(Shadow="Low", Texture="Low", Effects="Low", Sky="Low")  # 4 → ok
        presets = build_community_presets([
            _dv_report(1, graphics=few_keys),
            _dv_report(2, graphics=""),
            _dv_report(3, graphics="мусор без настроек"),
            _dv_report(4, graphics=four_keys, frame_limit="", target_fps="30 FPS", tdp=""),
        ])
        self.assertEqual([p.report_id for p in presets], [4])
        p = presets[0]
        self.assertEqual(p.level, 0)
        self.assertEqual(p.values, make_values(0, 100.0, 0.0))
        self.assertEqual(p.title, "Низкие настройки · без лимита")

    def test_dedupe_same_values_dv_and_sharedeck(self) -> None:
        # два одинаковых DV-отчёта → один пресет, reports_count 2
        low1 = _dv_report(10, graphics=HOGWARTS_LOW_TEXT, frame_limit="40", notes="first")
        low2 = _dv_report(11, graphics=HOGWARTS_LOW_TEXT, frame_limit="40", notes="second")
        presets = build_community_presets([low1, low2])
        self.assertEqual(len(presets), 1)
        self.assertEqual(presets[0].report_id, 10)
        self.assertEqual(presets[0].reports_count, 2)
        self.assertEqual(presets[0].source, "deckverified")
        self.assertEqual(presets[0].notes, "first")

        # ShareDeck high/100%/40fps + DV High(2)/100%/40fps → одинаковые values →
        # один пресет, source остаётся sharedeck, counts суммируются
        high_text = _dv_text(**{name: "High" for name in (
            "PostProcess", "Shadow", "Texture", "ViewDistance", "Effects",
            "Foliage", "Shading", "AntiAliasing", "Volumetrics", "Sky", "Population",
        )})
        sd = _sd_report(255, graphics="Пресет: high\nРазрешение: 1280×800", frame_limit="40fps", target_fps="40 FPS")
        dv = _dv_report(500, graphics=high_text, frame_limit="40", target_fps="60 FPS", tdp="")
        merged = build_community_presets([dv, sd])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].source, "sharedeck")
        self.assertEqual(merged[0].id, "sharedeck:high:100:40")
        self.assertEqual(merged[0].reports_count, 2)
        # ShareDeck-пресеты всегда впереди Deck Verified
        dv_unique = _dv_report(501, graphics=HOGWARTS_LOW_TEXT, frame_limit="40", target_fps="30 FPS")
        ordered = build_community_presets([dv_unique, sd])
        self.assertEqual([p.source for p in ordered], ["sharedeck", "deckverified"])

    def test_max_presets_sorting_and_garbage_input(self) -> None:
        reports = [
            _sd_report(1, graphics="Пресет: medium\nРазрешение: 1280×800", frame_limit="40fps", target_fps="36 FPS"),
            _sd_report(2, graphics="Пресет: high\nРазрешение: 1280×800", frame_limit="40fps", target_fps="40 FPS"),
            _sd_report(3, graphics="Пресет: high\nРазрешение: 1280×800", frame_limit="40fps", target_fps="40 FPS"),
            _sd_report(4, graphics="Пресет: low\nРазрешение: 1280×800", frame_limit="30fps", target_fps="30 FPS"),
            _dv_report(5, graphics=HOGWARTS_LOW_TEXT, frame_limit="40", target_fps="30-39 FPS"),
        ]
        all_presets = build_community_presets(reports, max_presets=10)
        self.assertEqual(len(all_presets), 4)
        # high count=2 первый; далее count=1 сортируются по target_fps убыв.: high 40, medium 36, low 30; DV в конце
        self.assertEqual(
            [p.id for p in all_presets],
            [
                "sharedeck:high:100:40",
                "sharedeck:medium:100:40",
                "sharedeck:low:100:30",
                "deckverified:5",
            ],
        )
        self.assertEqual(
            [p.id for p in build_community_presets(reports, max_presets=2)],
            ["sharedeck:high:100:40", "sharedeck:medium:100:40"],
        )
        self.assertEqual(
            [p.id for p in build_community_presets(reports, max_presets=3)],
            ["sharedeck:high:100:40", "sharedeck:medium:100:40", "sharedeck:low:100:30"],
        )
        self.assertEqual(build_community_presets(reports, max_presets=0), [])
        self.assertEqual(build_community_presets(reports, max_presets=-3), [])
        self.assertEqual(build_community_presets([]), [])
        self.assertEqual(build_community_presets(None), [])  # type: ignore[arg-type]
        self.assertEqual(
            build_community_presets([None, "garbage", 123, object(), {"source": "sharedeck"}, {"source": "other"}]),  # type: ignore[list-item]
            [],
        )
        # неизвестный source пропускается
        unknown = _sd_report(99)
        unknown.source = "other"
        self.assertEqual(build_community_presets([unknown]), [])

    def test_appid_used_for_sharedeck_url_fallback(self) -> None:
        report = _sd_report(123, url="")
        presets = build_community_presets([report], appid="271590")
        self.assertEqual(len(presets), 1)
        self.assertEqual(
            presets[0].report_url,
            "https://sharedeck.games/apps/271590#report_123",
        )


if __name__ == "__main__":
    unittest.main()
