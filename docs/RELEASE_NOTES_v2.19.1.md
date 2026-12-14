# FBC GUI v2.19.1 (build 386)

## Русская версия

**Исправлено ошибочное определение ридеров reMarkable как MTP-устройств при подключении по USB.**

**Исправления ошибок**
- **Корректное определение reMarkable при USB-подключении**: ридеры reMarkable (включая Paper Pro) больше не определяются как MTP-устройства, поэтому при их подключении не возникает ошибочная попытка открыть вкладку «Ридер» по протоколу MTP — доставка книг выполняется через нативный профиль reMarkable (USB Web, SSH/SFTP или Cloud API).

---

## English Version

**Fixed false MTP device detection when connecting reMarkable tablets over USB.**

**Bug Fixes**
- **Accurate USB Detection for reMarkable**: reMarkable devices (including Paper Pro) are no longer misidentified as MTP readers, preventing the Reader tab from attempting an unsupported MTP connection when plugged in — book delivery continues via the native reMarkable transport (USB Web, SSH/SFTP, or Cloud API).
