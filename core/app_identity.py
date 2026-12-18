"""Единый реестр брендовых, системных и репозиторных констант приложения Versto."""

from __future__ import annotations

# Имя и бренд приложения (Versto v3.0+, ранее FBC GUI)
APP_NAME = "Versto"
APP_FORMER_NAME = "FBC GUI"
APP_SLUG = "versto"
USER_DATA_DIR_NAME = "Versto"

# Устаревшие идентификаторы FBC GUI v2.x (для автомиграции данных, keyring и автозапуска)
LEGACY_APP_NAME = "FBC GUI"
LEGACY_APP_SLUG = "fbc-gui"
LEGACY_USER_DATA_DIR_NAME = "FBC_GUI"
LEGACY_KEYRING_SERVICE = "FBC_GUI"
LEGACY_MACOS_AGENT_LABEL = "eu.pashka.fbc-gui"
LEGACY_WINDOWS_RUN_VALUE_NAME = "FBC_GUI"

# Организация и контакты
ORG_NAME = "Paul Dykoun"
ORG_DOMAIN = "pashka.eu"
APP_EMAIL = "me@pashka.eu"
APP_URL = "versto.pashka.eu"

# GitHub-репозиторий и URL обновлений
REPO_OWNER = "PDykun"
REPO_NAME = "versto"
GITHUB_REPO = f"{REPO_OWNER}/{REPO_NAME}"
UPDATE_URL = f"https://github.com/{GITHUB_REPO}/releases/latest/download/version.json"
RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"

# Сетевой идентификатор и системные идентификаторы ОС
USER_AGENT_PRODUCT = "Versto"
KEYRING_SERVICE = "Versto"
MACOS_AGENT_LABEL = "eu.pashka.versto"
WINDOWS_RUN_VALUE_NAME = "Versto"
WINDOWS_APP_USER_MODEL_ID = "eu.pashka.versto"
