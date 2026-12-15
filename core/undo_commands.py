try:
    from PyQt6.QtGui import QUndoCommand
except ImportError:
    class QUndoCommand:  # type: ignore[no-redef]
        """Headless-заглушка QUndoCommand при отсутствии PyQt6."""

        def __init__(self, text=""):
            self._text = str(text or "")

        def text(self):
            return self._text

from core.queue_models import BookChange, BookStateSnapshot


def snapshot_book_state(data):
    """Создаёт снимок редактируемого состояния книги (метаданные, обложка и оверлей контента)."""
    return BookStateSnapshot.from_book_data(data).to_dict()


class UpdateBooksCommand(QUndoCommand):
    """Отменяет и повторяет изменение метаданных, обложки и/или очищенного контента книги."""

    def __init__(self, target, changes, text=""):
        super().__init__(text)
        self._target = target
        self._changes = []
        for ch in changes:
            if isinstance(ch, BookChange):
                self._changes.append(
                    {
                        "item_id": ch.item_id,
                        "before": ch.before.clone(),
                        "after": ch.after.clone(),
                    }
                )
            else:
                self._changes.append(
                    {
                        "item_id": ch["item_id"],
                        "before": BookStateSnapshot.from_mapping(ch["before"]),
                        "after": BookStateSnapshot.from_mapping(ch["after"]),
                    }
                )

    @staticmethod
    def _clone_snap(snap):
        return BookStateSnapshot.from_mapping(snap).to_dict()

    def redo(self):
        self._target._apply_book_snapshots([(ch["item_id"], ch["after"].to_dict()) for ch in self._changes])

    def undo(self):
        self._target._apply_book_snapshots([(ch["item_id"], ch["before"].to_dict()) for ch in self._changes])


class RemoveBooksCommand(QUndoCommand):
    """Отменяет и повторяет удаление одной или нескольких книг (включая очистку списка)."""

    def __init__(self, target, removed_entries, text=""):
        super().__init__(text)
        self._target = target
        # removed_entries: list[(row_index, item_id, data_dict)]
        self._removed_entries = sorted(
            [(int(r), item_id, data) for r, item_id, data in removed_entries],
            key=lambda x: x[0],
        )

    def redo(self):
        self._target._remove_items_by_ids([item_id for _, item_id, _ in self._removed_entries])

    def undo(self):
        self._target._restore_removed_items(self._removed_entries)


class ReorderBooksCommand(QUndoCommand):
    """Отменяет и повторяет изменение порядка строк таблицы."""

    def __init__(self, target, before_order, after_order, selected_ids=None, text=""):
        super().__init__(text)
        self._target = target
        self._before_order = list(before_order)
        self._after_order = list(after_order)
        self._selected_ids = list(selected_ids or [])

    def redo(self):
        self._target._apply_table_order(self._after_order, self._selected_ids)

    def undo(self):
        self._target._apply_table_order(self._before_order, self._selected_ids)
