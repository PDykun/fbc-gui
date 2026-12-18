"""Единый реестр брендовых, системных и репозиторных констант приложения.

В переходном релизе v2.21 все значения сохраняются идентичными v2.20, чтобы не менять
имя приложения, пути данных, ключи связки ключей и автозапуска до выхода Versto v3.0.
"""

from __future__ import annotations

# Имя и бренд приложения (в v2.21 не меняются)
APP_NAME = "FBC GUI"
APP_SLUG = "fbc-gui"
USER_DATA_DIR_NAME = "FBC_GUI"

# Организация и контакты
ORG_NAME = "Paul Dykoun"
ORG_DOMAIN = "pashka.eu"
APP_EMAIL = "me@pashka.eu"
APP_URL = "www.pashka.eu/fbc_gui"

# GitHub-репозиторий и URL обновлений (в v2.21 остаются на PDykun/fbc-gui;
# редиректы 301/302/308 на PDykun/versto обрабатываются автоматически)
REPO_OWNER = "PDykun"
REPO_NAME = "fbc-gui"
GITHUB_REPO = f"{REPO_OWNER}/{REPO_NAME}"
UPDATE_URL = f"https://github.com/{GITHUB_REPO}/releases/latest/download/version.json"
RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"

# Сетевой идентификатор и системные идентификаторы ОС
USER_AGENT_PRODUCT = "FBC-GUI"
KEYRING_SERVICE = "FBC_GUI"
MACOS_AGENT_LABEL = "eu.pashka.fbc-gui"
WINDOWS_RUN_VALUE_NAME = "FBC_GUI"
WINDOWS_APP_USER_MODEL_ID = "eu.pashka.fbc-gui"
