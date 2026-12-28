"""Bidirectional configuration bridge between AstrBot _conf_schema.json and phi-plugin."""

from __future__ import annotations

from typing import Any, Mapping, MutableMapping

RENDER_SETTINGS_KEYS = {
    "renderScale",
    "randerQuality",
    "timeout",
    "waitingTimeout",
    "renderQueueLimit",
    "renderNum",
    "commentsAPage",
    "B19MaxNum",
    "HistoryDayNum",
    "HistoryScoreDate",
    "HistoryScoreNum",
    "listScoreMaxNum",
    "WordB19Img",
    "WordSuggImg",
}

SYSTEM_SETTINGS_KEYS = {
    "defaultGlobal",
    "onLinePhiIllUrl",
    "githubProxy",
    "downIllUrl",
    "watchInfoPath",
    "allowComment",
    "allowChartTag",
    "autoPullPhiIll",
    "isGuild",
    "TapTapLoginQRcode",
    "SimpleBindReply",
    "MergeImageWithText",
    "LetterMarkdown",
    "openPhiPluginApi",
    "enableCustomThemeApi",
    "enableScoreStatisticsApi",
    "enableOnlineScoreApi",
    "enableAliasSyncTask",
    "aliasSyncTaskLog",
    "mutiNickWaitTimeOut",
    "otherinfo",
    "themeMarketDownloadOrigin",
    "chartPath",
    "debug",
}

GAME_SETTINGS_KEYS = {
    "GuessTipCd",
    "GuessTipRecall",
    "GuessTipDefaultLevel",
    "GuessTipChapter",
    "GuessTipBpm",
    "GuessTipComposer",
    "GuessTipLength",
    "GuessTipIllustrator",
    "GuessTipChartDifficulty",
    "GuessTipChartCombo",
    "GuessTipChartCharter",
    "LetterNum",
    "LetterMessageMode",
    "LetterIllustration",
    "LetterRevealCd",
    "LetterGuessCd",
    "LetterTipCd",
    "LetterTimeLength",
    "GuessTipsTipCD",
    "GuessTipsTipNum",
    "GuessTipsTimeout",
    "GuessTipsAnsTime",
    "FribGuessNumTable",
    "FribTimeout",
    "FribSelfGuessCd",
    "FribGroupGuessCd",
    "FribDefaultLevel",
    "FribNearVersion",
    "FribNearDifficulty",
    "FribNearBpm",
    "FribNearCombo",
    "GrksTolerance",
    "GrksMinRecord",
    "GrksMaxScore",
    "GrksPositionHintAt",
    "GrksHintRevealNum",
    "GrksTipCd",
    "GrksSoloCd",
    "GrksTimeLength",
    "GrksWrongLimit",
    "GrksStatsHint",
    "GrksPoolRefreshHours",
    "GrksMatchTurnTime",
}

API_CREDENTIAL_KEYS = {
    "apiBotClientId",
    "apiBotClientSecret",
    "apiBotSecretVersion",
}

SECTIONS: dict[str, set[str]] = {
    "render_settings": RENDER_SETTINGS_KEYS,
    "system_settings": SYSTEM_SETTINGS_KEYS,
    "game_settings": GAME_SETTINGS_KEYS,
    "api_credentials": API_CREDENTIAL_KEYS,
}

INT_ENUM_KEYS = {"onLinePhiIllUrl", "otherinfo", "GuessTipDefaultLevel"}
FLOAT_KEYS = {"FribNearDifficulty", "GrksTolerance"}
INT_KEYS = {
    "renderScale",
    "randerQuality",
    "timeout",
    "waitingTimeout",
    "renderQueueLimit",
    "renderNum",
    "commentsAPage",
    "B19MaxNum",
    "HistoryDayNum",
    "HistoryScoreDate",
    "HistoryScoreNum",
    "listScoreMaxNum",
    "mutiNickWaitTimeOut",
    "debug",
    "GuessTipCd",
    "LetterNum",
    "LetterRevealCd",
    "LetterGuessCd",
    "LetterTipCd",
    "LetterTimeLength",
    "GuessTipsTipCD",
    "GuessTipsTipNum",
    "GuessTipsTimeout",
    "GuessTipsAnsTime",
    "FribTimeout",
    "FribSelfGuessCd",
    "FribGroupGuessCd",
    "FribNearVersion",
    "FribNearBpm",
    "FribNearCombo",
    "GrksMinRecord",
    "GrksMaxScore",
    "GrksPositionHintAt",
    "GrksHintRevealNum",
    "GrksTipCd",
    "GrksSoloCd",
    "GrksTimeLength",
    "GrksWrongLimit",
    "GrksPoolRefreshHours",
    "GrksMatchTurnTime",
    "apiBotSecretVersion",
}


def _coerce_for_node(key: str, value: Any) -> Any:
    if value is None:
        return None
    if key == "githubProxy":
        if value is False or str(value).strip().lower() == "false":
            return False
        return str(value).strip()
    if key in INT_ENUM_KEYS or key in INT_KEYS:
        try:
            return int(value)
        except (TypeError, ValueError):
            return value
    if key in FLOAT_KEYS:
        try:
            return float(value)
        except (TypeError, ValueError):
            return value
    return value


def _coerce_for_astrbot(key: str, value: Any) -> Any:
    if key == "githubProxy" and value is False:
        return "false"
    if key in INT_ENUM_KEYS and value is not None:
        return str(value)
    return value


def build_node_settings(config: Mapping[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Convert nested AstrBotConfig into (phi_settings, runtime_options)."""
    cfg = config or {}
    settings: dict[str, Any] = {}

    if "cmdhead" in cfg and cfg["cmdhead"] is not None:
        settings["cmdhead"] = str(cfg["cmdhead"])

    render_backend = str(cfg.get("render_backend") or "auto").strip().lower()
    if render_backend not in {"auto", "playwright", "puppeteer", "shotium"}:
        render_backend = "auto"

    # shared.cjs validates `renderer` against ["puppeteer", "shotium", "auto"].
    # Map "playwright" to "auto" in phi settings while passing renderBackend="playwright"
    # so AstrBot's platform adapter resolves to the host Playwright renderer.
    settings["renderer"] = render_backend if render_backend in {"puppeteer", "shotium"} else "auto"

    for section_name, allowed_keys in SECTIONS.items():
        section = cfg.get(section_name)
        if not isinstance(section, Mapping):
            continue
        for key in allowed_keys:
            if key not in section or section[key] is None:
                continue
            settings[key] = _coerce_for_node(key, section[key])

    runtime = {
        "renderBackend": render_backend,
        "nodeExecutable": str(cfg.get("node_executable") or "").strip(),
        "autoInstallNodeDeps": bool(cfg.get("auto_install_node_deps", True)),
        "npmRegistry": str(cfg.get("npm_registry") or "").strip(),
        "chromiumPath": str(cfg.get("chromium_path") or "").strip(),
        "allowPlainPrefixInPrivate": bool(cfg.get("allow_plain_prefix_in_private", True)),
        "blockAfterHandled": bool(cfg.get("block_after_handled", True)),
    }
    return settings, runtime


def apply_node_settings_to_config(
    config: MutableMapping[str, Any] | None,
    updated_settings: Mapping[str, Any],
) -> bool:
    """Persist settings changed from Node side (e.g. /phi set or API credentials) back to AstrBotConfig."""
    if config is None or not isinstance(updated_settings, Mapping):
        return False

    key_to_section: dict[str, str] = {}
    for section_name, keys in SECTIONS.items():
        for key in keys:
            key_to_section[key] = section_name

    changed = False
    for key, raw_value in updated_settings.items():
        if key == "cmdhead":
            new_val = str(raw_value or "")
            if config.get("cmdhead") != new_val:
                config["cmdhead"] = new_val
                changed = True
            continue
        if key == "renderer":
            current = str(config.get("render_backend") or "auto").lower()
            target = str(raw_value or "auto").lower()
            if target == "auto" and current == "playwright":
                continue
            if target in {"auto", "puppeteer", "shotium"} and current != target:
                config["render_backend"] = target
                changed = True
            continue
        section_name = key_to_section.get(key)
        if not section_name:
            continue
        section = config.get(section_name)
        if not isinstance(section, MutableMapping):
            section = {}
            config[section_name] = section
        coerced = _coerce_for_astrbot(key, raw_value)
        if section.get(key) != coerced:
            section[key] = coerced
            changed = True

    if changed and hasattr(config, "save_config") and callable(getattr(config, "save_config")):
        config.save_config()
    return changed
