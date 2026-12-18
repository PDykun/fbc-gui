"""Диалоговые окна FBC GUI, разбитые по функциональным модулям."""

from ui.dialogs.audiobook_dialog import AudiobookDialog
from ui.dialogs.author_today_login_dialog import AuthorTodayLoginDialog
from ui.dialogs.book_edit import (
    BatchEditDialog,
    BookEditDialog,
)
from ui.dialogs.book_highlights_dialog import BookHighlightsDialog
from ui.dialogs.cleaner_rules import CleanerRulesDialog
from ui.dialogs.comic_preview_dialog import ComicPreviewDialog
from ui.dialogs.common import (
    _format_bytes_human,
    ask_themed_item,
    ask_themed_text,
    show_conversion_summary_dialog,
    show_themed_confirm,
    show_themed_message,
    show_update_dialog,
)
from ui.dialogs.cover_studio import (
    CoverStudioDialog,
    apply_cover_studio_to_books,
)
from ui.dialogs.first_run_wizard import FirstRunWizardDialog
from ui.dialogs.inspector import BatchCleanerDialog, BookInspectorDialog
from ui.dialogs.lan_server_dialog import LanServerDialog
from ui.dialogs.litres_login_dialog import LitresLoginDialog, is_embedded_browser_supported
from ui.dialogs.metadata_lookup import MetadataLookupDialog
from ui.dialogs.ollama_pull_dialog import OllamaPullDialog
from ui.dialogs.online_library_dialog import OnlineLibrarySourceDialog
from ui.dialogs.organizer import OrganizeBooksDialog
from ui.dialogs.progress import (
    ConversionProgressDialog,
    ImportProgressDialog,
)
from ui.dialogs.reverse_sync_dialog import ReverseSyncDialog
from ui.dialogs.setup_update import (
    FbcSetupDialog,
    RebrandUpdateDialog,
    UpdateDownloadDialog,
    show_rebrand_update_dialog,
)
from ui.dialogs.tts_script_dialog import TtsScriptDialog
from ui.dialogs.tts_setup_dialog import TtsSetupDialog
from ui.dialogs.voice_profiles_dialog import VoiceProfilesDialog
from ui.dialogs.watch_folder import WatchFolderRuleDialog
from ui.dialogs.web_article_dialog import WebArticleDialog
from ui.dialogs.xray_dialog import XRayDialog

__all__ = [
    "_format_bytes_human",
    "ask_themed_item",
    "ask_themed_text",
    "show_conversion_summary_dialog",
    "show_themed_confirm",
    "show_themed_message",
    "show_update_dialog",
    "ConversionProgressDialog",
    "ImportProgressDialog",
    "FirstRunWizardDialog",
    "FbcSetupDialog",
    "RebrandUpdateDialog",
    "UpdateDownloadDialog",
    "show_rebrand_update_dialog",
    "BatchCleanerDialog",
    "BookInspectorDialog",
    "CleanerRulesDialog",
    "ComicPreviewDialog",
    "LanServerDialog",
    "AuthorTodayLoginDialog",
    "LitresLoginDialog",
    "is_embedded_browser_supported",
    "OnlineLibrarySourceDialog",
    "OrganizeBooksDialog",
    "MetadataLookupDialog",
    "BatchEditDialog",
    "BookEditDialog",
    "BookHighlightsDialog",
    "ReverseSyncDialog",
    "WatchFolderRuleDialog",
    "WebArticleDialog",
    "CoverStudioDialog",
    "apply_cover_studio_to_books",
    "XRayDialog",
    "AudiobookDialog",
    "VoiceProfilesDialog",
    "OllamaPullDialog",
    "TtsScriptDialog",
    "TtsSetupDialog",
]
