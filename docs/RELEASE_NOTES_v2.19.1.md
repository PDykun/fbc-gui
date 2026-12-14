# FBC GUI v2.19.1 (build 387)

## Русская версия

**Добавлена нативная поддержка ридеров reMarkable во вкладке «Ридер» через USB Web (10.11.99.1) вместо ошибочного подключения по MTP.**

**Исправления ошибок**
- **Поддержка reMarkable во вкладке «Ридер»**: при подключении reMarkable (включая Paper Pro) по USB вкладка «Ридер» автоматически появляется с типом устройства `(reMarkable)` и читает список книг через встроенный USB-веб-интерфейс (`10.11.99.1`), без ошибочной попытки подключения по MTP. Поддерживаются рекурсивный просмотр папок, поиск, подсветка «На ридере» в Конвертере и Библиотеке, а также сохранение копий книг на компьютер.

---

## English Version

**Added native reMarkable support in the Reader tab via USB Web (10.11.99.1) instead of attempting an unsupported MTP connection.**

**Bug Fixes**
- **reMarkable Support in the Reader Tab**: when a reMarkable tablet (including Paper Pro) is connected over USB, the Reader tab now appears as `(reMarkable)` and loads the book catalog via the built-in USB Web interface (`10.11.99.1`) instead of failing with an MTP error. Supports recursive folder browsing, search, "On reader" highlighting in Converter and Library, and saving copies of books to your computer.
