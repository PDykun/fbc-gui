"""Типографский корректор текста FB2: склейка OCR-абзацев, нормализация диалогов, пунктуация и безопасная ёфикация."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from core.fb2.diagnostics import _NOTES_BODY_NAMES
from core.fb2.xml_io import _local_tag, _parse_fb2_root, serialize_fb2_root

# Контейнеры, внутри которых типографские правки текста запрещены
_SKIP_CONTAINERS = frozenset({"description", "binary", "stylesheet", "code", "table"})
# Контейнеры, внутри которых запрещена склейка абзацев (стихи, эпиграфы, заголовки, цитаты)
_NO_MERGE_CONTAINERS = frozenset({"poem", "stanza", "epigraph", "title", "cite", "annotation"})

# Символы, завершающие предложение (с учётом закрывающих кавычек/скобок)
_SENTENCE_END_RE = re.compile(r"""[.!?…:;]["»”)\]]*\s*$""")
# Начало абзаца-диалога (дефис, длинное/короткое тире, минус)
_DIALOGUE_START_RE = re.compile(r"^\s*(?:--|—|–|−|-)(?:\s+|\S)")
_DIALOGUE_LEADING_DASH_RE = re.compile(r"^(\s*)(?:--|—|–|−|-(?=\s))(\s*)")
# Признак переноса слова в конце OCR-строки: «пере-» или «пере\u00ad»
_HYPHEN_BREAK_RE = re.compile(r"([А-Яа-яЁёA-Za-z]{2,})(?:-\s*|\u00ad\s*)$")
# Начало следующего абзаца со строчной буквы (продолжение оборванной строки)
_LOWER_CONT_RE = re.compile(r"^\s*([а-яёa-z])")
_PUNCT_CONT_RE = re.compile(r"^\s*[,;:\)\]]")
# Слова с настоящим дефисом, которые нельзя склеивать без дефиса при OCR-переносе
_COMPOUND_HYPHEN_PREFIXES = frozenset({
    "из", "по", "кое", "пол", "полу", "вице", "экс", "мини", "макси",
    "супер", "ультра", "контр", "обер", "унтер", "штаб", "пресс",
    "кило", "мега", "гига", "микро", "макро", "теле", "радио", "авто",
    "авиа", "фото", "видео", "аудио", "веб", "онлайн", "офлайн",
})
_COMPOUND_HYPHEN_SUFFIXES = frozenset({
    "то", "либо", "нибудь", "таки", "ка", "де", "с", "тка", "тко",
})

# Кириллица для определения русскоязычных абзацев
_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
# Защита URL / email / чисел при пунктуационной нормализации
_PROTECTED_SPAN_RE = re.compile(
    r"(?:https?://\S+|www\.\S+|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})"
)

# Прямая речь внутри абзаца: «...» - сказал он  /  — ..., - сказал он, - ...
_DIALOGUE_MID_DASH_RE = re.compile(r"([,!?.…»])\s+(?:--|–|−|-)\s+(?=[а-яёa-zА-ЯЁA-Z«\"])")
_DIALOGUE_MID_EMDASH_SPACE_RE = re.compile(r"([,!?.…»]) — ")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"[ \t]+([,.;:!?»)])")
_SPACE_AFTER_OPEN_RE = re.compile(r"([«(])[ \t]+")
_ELLIPSIS_RE = re.compile(r"(?<!\.)\.{3}(?!\.)")
_SPACED_HYPHEN_RE = re.compile(r"(?<=\S)[ \t]+(?:--|–|-)[ \t]+(?=\S)")

# Словарь 100% однозначной ёфикации (БЕЗ омографов вроде все/всё, небо/нёбо, мел/мёл,
# берет/берёт, черт/чёрт, осел/осёл, весел/вёсел, поем/поём, передохнем/передохнём,
# узнаем/узнаём, совершенный/совершённый, села/сёла, ведро/вёдро).
_SAFE_YO_EXACT: dict[str, str] = {
    # Наречия, местоимения, частицы, союзы
    "еще": "ещё",
    "ее": "её",
    "нее": "неё",
    "мое": "моё",
    "твое": "твоё",
    "свое": "своё",
    "чье": "чьё",
    "причем": "причём",
    "нипочем": "нипочём",
    "почем": "почём",
    "вперед": "вперёд",
    "наперед": "наперёд",
    "поперек": "поперёк",
    "вдвоем": "вдвоём",
    "втроем": "втроём",
    "живьем": "живьём",
    "тайком": "тайком",  # не содержит ё, не используется
    "кругом": "кругом",  # не содержит ё, не используется
    # Частые глаголы (формы на -ёт/-ём/-ёте/-ётся/-шёл/-нёс)
    "идет": "идёт", "идем": "идём", "идете": "идёте",
    "придет": "придёт", "придем": "придём", "придете": "придёте",
    "уйдет": "уйдёт", "уйдем": "уйдём", "уйдете": "уйдёте",
    "пойдет": "пойдёт", "пойдем": "пойдём", "пойдете": "пойдёте",
    "найдет": "найдёт", "найдем": "найдём", "найдете": "найдёте",
    "пройдет": "пройдёт", "пройдем": "пройдём", "пройдете": "пройдёте",
    "дойдет": "дойдёт", "дойдем": "дойдём", "дойдете": "дойдёте",
    "зайдет": "зайдёт", "зайдем": "зайдём", "зайдете": "зайдёте",
    "войдет": "войдёт", "войдем": "войдём", "войдете": "войдёте",
    "сойдет": "сойдёт", "сойдем": "сойдём", "сойдете": "сойдёте",
    "отойдет": "отойдёт", "подойдет": "подойдёт", "перейдет": "перейдёт", "обойдет": "обойдёт",
    "пришел": "пришёл", "ушел": "ушёл", "пошел": "пошёл", "вошел": "вошёл",
    "дошел": "дошёл", "зашел": "зашёл", "нашел": "нашёл", "обошел": "обошёл",
    "отошел": "отошёл", "перешел": "перешёл", "подошел": "подошёл", "прошел": "прошёл",
    "сошел": "сошёл", "разошелся": "разошёлся", "нашелся": "нашёлся", "пришелся": "пришёлся",
    "принес": "принёс", "унес": "унёс", "понес": "понёс", "внес": "внёс",
    "нанес": "нанёс", "отнес": "отнёс", "перенес": "перенёс", "поднес": "поднёс",
    "пронес": "пронёс", "снес": "снёс",
    "дает": "даёт", "даем": "даём", "даете": "даёте",
    "встает": "встаёт", "устает": "устаёт", "остается": "остаётся", "остаемся": "остаёмся",
    "достает": "достаёт", "передает": "передаёт", "продает": "продаёт", "создает": "создаёт",
    "издает": "издаёт", "сдает": "сдаёт", "отдает": "отдаёт", "подает": "подаёт", "задает": "задаёт",
    "живет": "живёт", "живем": "живём", "живете": "живёте",
    "зовет": "зовёт", "зовем": "зовём", "зовете": "зовёте",
    "ждет": "ждёт", "ждем": "ждём", "ждете": "ждёте",
    "берем": "берём", "берете": "берёте",
    "несет": "несёт", "несем": "несём", "несете": "несёте",
    "ведет": "ведёт", "ведем": "ведём", "ведете": "ведёте",
    "везет": "везёт", "везем": "везём", "везете": "везёте",
    "растет": "растёт", "растем": "растём", "растете": "растёте",
    "цветет": "цветёт", "поет": "поёт", "поете": "поёте",
    "пьет": "пьёт", "пьем": "пьём", "пьете": "пьёте",
    "бьет": "бьёт", "бьем": "бьём", "бьете": "бьёте",
    "льет": "льёт", "льем": "льём", "льете": "льёте",
    "шьет": "шьёт", "шьем": "шьём", "шьете": "шьёте",
    "смеется": "смеётся", "смеемся": "смеёмся", "смеетесь": "смеётесь",
    "вернется": "вернётся", "вернемся": "вернёмся", "повернет": "повернёт",
    "улыбнется": "улыбнётся", "проснется": "проснётся", "коснется": "коснётся",
    "начнется": "начнётся", "начнет": "начнёт", "начнем": "начнём", "начнете": "начнёте",
    "поймет": "поймёт", "поймем": "поймём", "поймете": "поймёте",
    "возьмет": "возьмёт", "возьмем": "возьмём", "возьмете": "возьмёте",
    "течет": "течёт", "печет": "печёт", "бережет": "бережёт", "стережет": "стережёт",
    "жжет": "жжёт", "лжет": "лжёт", "рвет": "рвёт", "плывет": "плывёт", "плывем": "плывём",
    "ревет": "ревёт", "клюет": "клюёт", "плюет": "плюёт", "жует": "жуёт", "кует": "куёт",
    "врет": "врёт", "врем": "врём", "умрет": "умрёт", "умрем": "умрём", "замрет": "замрёт",
    "упадет": "упадёт", "пропадет": "пропадёт", "попадет": "попадёт",
    "приведет": "приведёт", "проведет": "проведёт", "переведет": "переведёт",
    "произведет": "произведёт", "заведет": "заведёт", "уведет": "уведёт", "отведет": "отведёт",
    "принесет": "принесёт", "унесет": "унесёт", "понесет": "понесёт", "отнесет": "отнесёт",
    "перенесет": "перенесёт", "спасет": "спасёт", "трясет": "трясёт", "потрясет": "потрясёт",
    "прочтет": "прочтёт", "прочтем": "прочтём", "сочтет": "сочтёт", "учтет": "учтёт",
    "назовет": "назовёт", "позовет": "позовёт", "отзовется": "отзовётся",
    "проживет": "проживёт", "выживет": "выживёт", "доживет": "доживёт", "переживет": "переживёт",
    "оживет": "оживёт", "заживет": "заживёт", "обретет": "обретёт", "приобретет": "приобретёт",
    # Существительные (точные формы)
    "пес": "пёс", "мед": "мёд", "лед": "лёд", "лен": "лён",
    "костер": "костёр", "шатер": "шатёр", "ковер": "ковёр", "бобер": "бобёр",
    "орел": "орёл", "козел": "козёл", "котел": "котёл", "огонек": "огонёк",
    "ребенок": "ребёнок", "котенок": "котёнок", "теленок": "телёнок",
    "поросенок": "поросёнок", "цыпленок": "цыплёнок", "лисенок": "лисёнок",
    "тигренок": "тигрёнок", "львенок": "львёнок", "слоненок": "слонёнок",
    "орленок": "орлёнок", "утенок": "утёнок", "гусенок": "гусёнок",
    "жеребенок": "жеребёнок", "ягненок": "ягнёнок",
    "ружье": "ружьё", "копье": "копьё", "белье": "бельё", "жилье": "жильё",
    "вранье": "враньё", "зверье": "зверьё", "старье": "старьё", "чутье": "чутьё",
    "питье": "питьё", "литье": "литьё", "шитье": "шитьё", "мытье": "мытьё",
    "бытье": "бытьё", "нытье": "нытьё",
    "слезы": "слёзы", "слез": "слёз", "слезами": "слёзами", "слезах": "слёзах",
    "звезды": "звёзды", "звезд": "звёзд", "звездам": "звёздам", "звездами": "звёздами", "звездах": "звёздах",
    "гнезда": "гнёзда", "гнезд": "гнёзд", "гнездам": "гнёздам", "гнездами": "гнёздами", "гнездах": "гнёздах",
    "бревна": "брёвна", "бревен": "брёвен", "бревнам": "брёвнам", "бревнами": "брёвнами", "бревнах": "брёвнах",
    "зерна": "зёрна", "зерен": "зёрен", "зернам": "зёрнам", "зернами": "зёрнами", "зернах": "зёрнах",
    "ребра": "рёбра", "ребер": "рёбер", "ребрам": "рёбрам", "ребрами": "рёбрами", "ребрах": "рёбрах",
    "колеса": "колёса", "колес": "колёс", "колесам": "колёсам", "колесами": "колёсами", "колесах": "колёсах",
    "озера": "озёра", "озер": "озёр", "озерам": "озёрам", "озерами": "озёрами", "озерах": "озёрах",
    "сестры": "сёстры", "сестер": "сестёр", "сестрам": "сёстрам", "сестрами": "сёстрами", "сестрах": "сёстрах",
    "щеки": "щёки", "щек": "щёк", "щекам": "щёкам", "щеками": "щёками", "щеках": "щёках",
    "весла": "вёсла", "веслам": "вёслам", "веслами": "вёслами", "веслах": "вёслах",
    "учеба": "учёба", "учебы": "учёбы", "учебе": "учёбе", "учебу": "учёбу", "учебой": "учёбой",
    "елка": "ёлка", "елки": "ёлки", "елке": "ёлке", "елку": "ёлку", "елкой": "ёлкой", "елок": "ёлок",
    "ежик": "ёжик", "ежика": "ёжика", "ежику": "ёжику", "ежиком": "ёжиком", "ежики": "ёжики",
    "тетя": "тётя", "тети": "тёти", "тете": "тёте", "тетю": "тётю", "тетей": "тётей",
    "щелка": "щёлка", "щелки": "щёлки", "щелке": "щёлке", "щелку": "щёлку",
}
# Убираем служебные заглушки без ё
_SAFE_YO_EXACT = {k: v for k, v in _SAFE_YO_EXACT.items() if k != v}

# Однозначные основы (префикс -> замена), проверяемые по началу слова
_SAFE_YO_STEMS: tuple[tuple[str, str], ...] = (
    # Прилагательные и наречия
    ("черн", "чёрн"), ("желт", "жёлт"), ("зелен", "зелён"), ("тепл", "тёпл"),
    ("темн", "тёмн"), ("тяжел", "тяжёл"), ("весел", "весел"),  # весел исключён (омограф весел/весёлый)
    ("дешев", "дешёв"), ("четк", "чётк"), ("жестк", "жёстк"), ("легк", "лёгк"),
    ("мертв", "мёртв"), ("пестр", "пёстр"), ("серьезн", "серьёзн"), ("надежн", "надёжн"),
    ("далек", "далёк"), ("учен", "учён"), ("чертов", "чёртов"), ("чертик", "чёртик"),
    # Существительные на -ёт / -ём / -ёр / -ёк / -ётк / -ёп
    ("самолет", "самолёт"), ("вертолет", "вертолёт"), ("пулемет", "пулемёт"),
    ("счет", "счёт"), ("расчет", "расчёт"), ("учет", "учёт"), ("отчет", "отчёт"),
    ("почет", "почёт"), ("зачет", "зачёт"), ("налет", "налёт"), ("перелет", "перелёт"),
    ("полет", "полёт"), ("пролет", "пролёт"), ("взлет", "взлёт"), ("отлет", "отлёт"), ("прилет", "прилёт"),
    ("прием", "приём"), ("подъем", "подъём"), ("объем", "объём"), ("разъем", "разъём"),
    ("съемк", "съёмк"), ("наемн", "наёмн"),
    ("актер", "актёр"), ("шахтер", "шахтёр"), ("шофер", "шофёр"), ("монтажер", "монтажёр"),
    ("режиссер", "режиссёр"), ("тренажер", "тренажёр"), ("дирижер", "дирижёр"),
    ("массажер", "массажёр"), ("стажер", "стажёр"), ("боксер", "боксёр"), ("дублер", "дублёр"),
    ("контролер", "контролёр"), ("жонглер", "жонглёр"), ("фантазер", "фантазёр"),
    ("гипнотизер", "гипнотизёр"), ("призер", "призёр"), ("партнер", "партнёр"),
    ("берез", "берёз"), ("черемух", "черёмух"), ("клен", "клён"),
    ("щетк", "щётк"), ("щечк", "щёчк"), ("желуд", "жёлуд"), ("желоб", "жёлоб"),
    ("жернов", "жёрнов"), ("шелк", "шёлк"), ("шепот", "шёпот"),
    ("расческ", "расчёск"), ("прическ", "причёск"), ("печенк", "печёнк"),
    ("сгущенк", "сгущёнк"), ("тушенк", "тушёнк"), ("звездочк", "звёздочк"),
    ("перекрестк", "перекрёстк"), ("перекресток", "перекрёсток"),
    ("наперсток", "напёрсток"), ("поселок", "посёлок"), ("поселк", "посёлк"),
    # Причастия (однозначные формы на -ённ / -ён)
    ("убежден", "убеждён"), ("рожден", "рождён"), ("побежден", "побеждён"),
    ("освобожден", "освобождён"), ("награжден", "награждён"), ("подтвержден", "подтверждён"),
    ("предупрежден", "предупреждён"), ("вооружен", "вооружён"), ("окружен", "окружён"),
    ("погружен", "погружён"), ("заражен", "заражён"), ("поражен", "поражён"),
    ("отражен", "отражён"), ("изображен", "изображён"), ("раздражен", "раздражён"),
    ("удивлен", "удивлён"), ("влюблен", "влюблён"), ("изумлен", "изумлён"),
    ("оскорблен", "оскорблён"), ("ослеплен", "ослеплён"), ("утомлен", "утомлён"),
    ("вдохновлен", "вдохновлён"), ("восхищен", "восхищён"), ("смущен", "смущён"),
    ("возмущен", "возмущён"), ("посвящен", "посвящён"), ("запрещен", "запрещён"),
    ("защищен", "защищён"), ("разрешен", "разрешён"), ("лишен", "лишён"),
    ("решен", "решён"), ("завершен", "завершён"), ("сокращен", "сокращён"),
    ("упрощен", "упрощён"), ("превращен", "превращён"), ("помещен", "помещён"),
    ("освещен", "освещён"), ("оснащен", "оснащён"), ("спасен", "спасён"),
    ("принесен", "принесён"), ("унесен", "унесён"), ("нанесен", "нанесён"),
    ("приведен", "приведён"), ("проведен", "проведён"), ("переведен", "переведён"),
    ("произведен", "произведён"), ("подведен", "подведён"), ("заведен", "заведён"),
    ("обречен", "обречён"), ("увлечен", "увлечён"), ("привлечен", "привлечён"),
    ("извлечен", "извлечён"), ("отвлечен", "отвлечён"), ("заключен", "заключён"),
    ("включен", "включён"), ("исключен", "исключён"), ("подключен", "подключён"),
    ("отключен", "отключён"), ("переключен", "переключён"), ("обретен", "обретён"),
    ("изобретен", "изобретён"), ("приобретен", "приобретён"), ("напряжен", "напряжён"),
    ("воспален", "воспалён"), ("определен", "определён"), ("разделен", "разделён"),
    ("отделен", "отделён"), ("уделен", "уделён"), ("удален", "удалён"),
)
# Исключения для основ, где корень совпадает с формой без ё (например, «чернила», «черновик», «желток», «тепло», «темнота», «легко» и т.п.)
_SAFE_YO_STEM_EXCLUSIONS = frozenset({
    "чернил", "черновик", "чернозем", "черномор", "чернобыл", "чернокниж", "чернокож",
    "чернолес", "чернооч", "чернослив", "черносотен", "чернорабоч", "чернотал", "чернобур",
    "чернеть", "чернел", "чернеет", "чернеют", "чернеющ", "черниг", "чернец", "черник",
    "желток", "желтк", "желтух", "желтеть", "желтел", "желтеет", "желтеют", "желтизн", "желторо",
    "зеленить", "зеленеть", "зеленел", "зеленеет", "зеленеют", "зелень", "зелени", "зеленью", "зеленщ", "зеленк",
    "теплеть", "теплел", "теплеет", "теплиц", "теплит", "тепло", "тепла", "теплу", "теплом", "тепле",
    "теплот", "теплоход", "тепловоз", "теплообмен", "теплосет", "теплота", "теплоты", "теплоте", "теплоту",
    "темнеть", "темнел", "темнеет", "темнеют", "темниц", "темнот", "темно", "темнокож", "темноволос",
    "тяжелеть", "тяжело", "тяжелоатлет", "тяжеловоз", "тяжеловес", "тяжелобольн", "тяжелодум",
    "дешеветь", "дешевизн", "дешевле",
    "жестян", "жесткошерст",
    "легко", "легковес", "легковер", "легковозбуд", "легковосплам", "легкомыслен", "легкоатлет", "легководн", "легкосплав",
    "мертвец", "мертветь", "мертвечин", "мертво", "мертворожден",
    "пестреть", "пестрот", "пестро",
    "далеко", "далече", "далекоидущ",
    "ученик", "учениц", "ученич", "учение", "учения", "учению", "учением", "учении", "учений", "учениям",
    "счетовод", "счетчик", "расчетлив",
    "березняк", "березник", "березовик",
    "кленов",
    "шелков", "шелкопряд", "шелковиц", "шелкограф",
    "шепотком",
    "желудок", "желудк", "желудоч",
    "решение", "решения", "решению", "решением", "решении", "решений", "решениям",
    "отделение", "отделения", "отделению", "отделением", "отделении", "отделений",
    "разделение", "разделения", "определение", "определения", "удаление", "удаления",
    "убеждение", "убеждения", "рождение", "рождения", "освобождение", "награждение",
    "подтверждение", "предупреждение", "вооружение", "окружение", "погружение",
    "заражение", "поражение", "отражение", "изображение", "раздражение",
    "удивление", "изумление", "оскорбление", "ослепление", "утомление", "вдохновение",
    "восхищение", "смущение", "возмущение", "посвящение", "запрещение", "защищение",
    "разрешение", "лишение", "завершение", "сокращение", "упрощение", "превращение",
    "помещение", "освещение", "оснащение", "спасение", "принесение", "перенесение",
    "приведение", "проведение", "переведение", "произведение", "подведение", "заведение",
    "увлечение", "привлечение", "извлечение", "отвлечение", "заключение", "включение",
    "исключение", "подключение", "отключение", "переключение", "обретение", "изобретение",
    "приобретение", "напряжение", "воспаление",
})
_ACTIVE_YO_STEMS: tuple[tuple[str, str], ...] = tuple(
    (k, v) for k, v in _SAFE_YO_STEMS if k != v
)
_CYR_WORD_RE = re.compile(r"\b[А-Яа-яЁё]{2,}\b")


@dataclass
class TypographyOptions:
    """Набор активных правил типографского корректора."""

    merge_ocr_paragraphs: bool = True
    normalize_dialogues: bool = True
    fix_punctuation_and_spaces: bool = True
    yoficate: bool = False

    def any_enabled(self) -> bool:
        return bool(
            self.merge_ocr_paragraphs
            or self.normalize_dialogues
            or self.fix_punctuation_and_spaces
            or self.yoficate
        )


@dataclass
class TypographyChange:
    """Образец изменения для предпросмотра «Было / Стало» в Инспекторе."""

    category: str  # "ocr_merge" | "dialogue" | "punctuation" | "yoficate"
    before: str
    after: str
    chapter_title: str = ""


@dataclass
class TypographyResult:
    """Итоги типографской обработки FB2 (превью или применение)."""

    xml_bytes: bytes
    ocr_merged: int = 0
    dialogues_normalized: int = 0
    punctuation_fixed: int = 0
    yoficated_words: int = 0
    paragraphs_modified: int = 0
    samples: list[TypographyChange] = field(default_factory=list)

    @property
    def total_changes(self) -> int:
        return (
            self.ocr_merged
            + self.dialogues_normalized
            + self.punctuation_fixed
            + self.yoficated_words
        )

    def to_stats_dict(self) -> dict[str, int]:
        return {
            "ocr_merged": self.ocr_merged,
            "dialogues_normalized": self.dialogues_normalized,
            "punctuation_fixed": self.punctuation_fixed,
            "yoficated_words": self.yoficated_words,
            "paragraphs_modified": self.paragraphs_modified,
            "total_changes": self.total_changes,
        }


def _elem_text(elem) -> str:
    return "".join(elem.itertext())


def _compact_preview(text: str, limit: int = 240) -> str:
    clean = re.sub(r"\s+", " ", (text or "")).strip()
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _section_title(section_elem) -> str:
    for child in section_elem:
        if _local_tag(child) == "title":
            txt = re.sub(r"\s+", " ", _elem_text(child)).strip()
            if txt:
                return txt[:80]
            break
    return ""


def _preserve_case(orig: str, repl: str) -> str:
    if orig.isupper():
        return repl.upper()
    if orig and orig[0].isupper():
        return repl[0].upper() + repl[1:]
    return repl


def _yoficate_word(word: str) -> str:
    if "ё" in word or "Ё" in word:
        return word
    if "е" not in word and "Е" not in word:
        return word
    low = word.lower()
    exact = _SAFE_YO_EXACT.get(low)
    if exact is not None:
        return _preserve_case(word, exact)
    for exc in _SAFE_YO_STEM_EXCLUSIONS:
        if low.startswith(exc):
            return word
    for stem, repl_stem in _ACTIVE_YO_STEMS:
        if low.startswith(stem):
            candidate = repl_stem + low[len(stem):]
            return _preserve_case(word, candidate)
    return word


def _yoficate_text(text: str) -> tuple[str, int]:
    if not text or ("е" not in text and "Е" not in text):
        return text, 0
    count = 0

    def _sub(match):
        nonlocal count
        w = match.group(0)
        nw = _yoficate_word(w)
        if nw != w:
            count += 1
        return nw

    out = _CYR_WORD_RE.sub(_sub, text)
    return out, count


def _replace_straight_quotes(text: str) -> str:
    """Заменяет прямые двойные кавычки на «ёлочки» (и вложенные „лапки“) в сбалансированных парах."""
    if '"' not in text or text.count('"') < 2 or text.count('"') % 2 != 0:
        return text
    if not _CYRILLIC_RE.search(text):
        return text
    out = []
    depth = 0
    n = len(text)
    for i, ch in enumerate(text):
        if ch != '"':
            out.append(ch)
            continue
        prev_ch = text[i - 1] if i > 0 else ""
        next_ch = text[i + 1] if i + 1 < n else ""
        is_open = (
            depth == 0
            or (prev_ch in " \t\n\r([«„—–-" and next_ch not in " \t\n\r.,;:!?)]»“")
        )
        if is_open:
            out.append("«" if depth == 0 else "„")
            depth += 1
        else:
            depth = max(0, depth - 1)
            out.append("»" if depth == 0 else "“")
    return "".join(out)


def _fix_punctuation_text(text: str) -> tuple[str, int]:
    if not text:
        return text, 0
    placeholders: list[str] = []

    def _stash(m):
        idx = len(placeholders)
        placeholders.append(m.group(0))
        return f"\x00URL{idx}\x00"

    work = _PROTECTED_SPAN_RE.sub(_stash, text)
    orig = work

    work = _MULTI_SPACE_RE.sub(" ", work)
    work = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", work)
    work = _SPACE_AFTER_OPEN_RE.sub(r"\1", work)
    work = _ELLIPSIS_RE.sub("…", work)
    work = _SPACED_HYPHEN_RE.sub("\u00a0— ", work)
    work = _replace_straight_quotes(work)

    changed = 1 if work != orig else 0
    if placeholders:
        for idx, val in enumerate(placeholders):
            work = work.replace(f"\x00URL{idx}\x00", val)
    return work, changed


def _normalize_dialogue_paragraph(p_elem) -> int:
    """Нормализует тире в начале абзаца-диалога и внутри прямой речи, сохраняя inline-теги."""
    changes = 0
    full_txt = _elem_text(p_elem)
    if not full_txt.strip():
        return 0

    # 1. Начало абзаца-диалога (в первом текстовом узле <p>)
    first_text = p_elem.text or ""
    if first_text:
        m = _DIALOGUE_LEADING_DASH_RE.match(first_text)
        if m:
            lead_ws = m.group(1)
            rest = first_text[m.end():]
            # Не трогаем списки вида "- 1." или отрицательные числа "-5"
            if rest and not rest[0].isdigit():
                normalized = f"{lead_ws}—\u00a0{rest}"
                if normalized != first_text:
                    p_elem.text = normalized
                    changes += 1

    # 2. Атрибуция прямой речи внутри абзаца: «...» - сказал он  /  — ..., - сказал он
    if _CYRILLIC_RE.search(full_txt):
        for node_is_tail, elem in _iter_text_slots(p_elem):
            txt = elem.tail if node_is_tail else elem.text
            if not txt:
                continue
            new_txt = _DIALOGUE_MID_DASH_RE.sub("\\1\u00a0— ", txt)
            new_txt = _DIALOGUE_MID_EMDASH_SPACE_RE.sub("\\1\u00a0— ", new_txt)
            if new_txt != txt:
                if node_is_tail:
                    elem.tail = new_txt
                else:
                    elem.text = new_txt
                changes += 1

    return changes


def _iter_text_slots(elem):
    """Итерирует текстовые слоты (is_tail, element) элемента и его inline-потомков, пропуская <code>."""
    yield False, elem
    for child in elem:
        if _local_tag(child) in _SKIP_CONTAINERS:
            if child.tail:
                yield True, child
            continue
        yield from _iter_text_slots(child)
        yield True, child


def _should_merge_ocr_pair(p1, p2) -> tuple[bool, str]:
    """Определяет, нужно ли склеить p1 и p2 как разорванный OCR-абзац.

    Возвращает (should_merge, join_mode), где join_mode ∈ {"space", "dehyphen", "keep_hyphen"}.
    """
    t1 = _elem_text(p1).rstrip()
    t2 = _elem_text(p2).lstrip()
    if not t1 or not t2:
        return False, "space"
    # Не склеиваем короткие строки, похожие на заголовки или подписи, если нет явного переноса
    if _DIALOGUE_START_RE.match(t2):
        return False, "space"

    # Случай 1: явный перенос слова дефисом или мягким переносом в конце p1 + строчная буква в начале p2
    hm = _HYPHEN_BREAK_RE.search(t1)
    if hm and _LOWER_CONT_RE.match(t2):
        left_word = hm.group(1).lower()
        next_word_m = re.match(r"([а-яёa-z]+)", t2)
        next_word = next_word_m.group(1).lower() if next_word_m else ""
        keep_hyphen = (left_word in _COMPOUND_HYPHEN_PREFIXES) or (next_word in _COMPOUND_HYPHEN_SUFFIXES)
        return True, ("keep_hyphen" if keep_hyphen else "dehyphen")

    # Случай 2: p1 не завершён знаком конца предложения, а p2 начинается со строчной буквы или знака продолжения
    if len(t1) < 12:
        return False, "space"
    if _SENTENCE_END_RE.search(t1):
        return False, "space"
    if _LOWER_CONT_RE.match(t2) or _PUNCT_CONT_RE.match(t2):
        return True, "space"
    return False, "space"


def _strip_trailing_hyphen(elem) -> None:
    """Убирает конечный дефис / мягкий перенос в последнем текстовом слоте элемента."""
    if len(elem) > 0:
        last_child = elem[-1]
        if last_child.tail and last_child.tail.strip():
            last_child.tail = re.sub(r"(?:-|\u00ad)\s*$", "", last_child.tail)
            return
        _strip_trailing_hyphen(last_child)
        return
    if elem.text:
        elem.text = re.sub(r"(?:-|\u00ad)\s*$", "", elem.text)


def _strip_leading_spaces(elem) -> None:
    if elem.text:
        elem.text = elem.text.lstrip()


def _append_paragraph_contents(target_p, source_p, *, join_mode: str) -> None:
    """Переносит текст и inline-потомков source_p в конец target_p."""
    if join_mode == "dehyphen":
        _strip_trailing_hyphen(target_p)
        _strip_leading_spaces(source_p)
        sep = ""
    elif join_mode == "keep_hyphen":
        _strip_leading_spaces(source_p)
        sep = ""
    else:
        sep = " "

    src_head = (source_p.text or "").lstrip()

    if len(target_p) > 0:
        last_child = target_p[-1]
        prev_tail = (last_child.tail or "").rstrip()
        last_child.tail = f"{prev_tail}{sep}{src_head}" if (prev_tail or src_head) else ""
    else:
        prev_txt = (target_p.text or "").rstrip()
        target_p.text = f"{prev_txt}{sep}{src_head}" if (prev_txt or src_head) else ""

    for child in list(source_p):
        source_p.remove(child)
        target_p.append(child)


def _merge_ocr_in_section(section_elem, chapter_title: str, result: TypographyResult, max_samples: int) -> None:
    i = 0
    while i < len(section_elem) - 1:
        el1 = section_elem[i]
        el2 = section_elem[i + 1]
        if _local_tag(el1) != "p" or _local_tag(el2) != "p":
            i += 1
            continue
        should_merge, join_mode = _should_merge_ocr_pair(el1, el2)
        if not should_merge:
            i += 1
            continue

        before_preview = f"{_compact_preview(_elem_text(el1), 115)}\n↳ {_compact_preview(_elem_text(el2), 115)}"
        _append_paragraph_contents(el1, el2, join_mode=join_mode)
        section_elem.remove(el2)
        result.ocr_merged += 1
        result.paragraphs_modified += 1
        if len(result.samples) < max_samples:
            result.samples.append(
                TypographyChange(
                    category="ocr_merge",
                    before=before_preview,
                    after=_compact_preview(_elem_text(el1), 240),
                    chapter_title=chapter_title,
                )
            )
        # Не увеличиваем i: проверяем, не оборван ли и следующий абзац (многострочный OCR-блок)


def _process_paragraph_text(
    p_elem,
    options: TypographyOptions,
    chapter_title: str,
    result: TypographyResult,
    max_samples: int,
) -> None:
    before_full = _elem_text(p_elem)
    if not before_full.strip():
        return

    para_changed = False

    if options.normalize_dialogues:
        d_cnt = _normalize_dialogue_paragraph(p_elem)
        if d_cnt:
            result.dialogues_normalized += d_cnt
            para_changed = True
            if len(result.samples) < max_samples:
                result.samples.append(
                    TypographyChange(
                        category="dialogue",
                        before=_compact_preview(before_full),
                        after=_compact_preview(_elem_text(p_elem)),
                        chapter_title=chapter_title,
                    )
                )

    if options.fix_punctuation_and_spaces:
        before_punct = _elem_text(p_elem)
        p_cnt = 0
        for is_tail, elem in _iter_text_slots(p_elem):
            txt = elem.tail if is_tail else elem.text
            if not txt:
                continue
            new_txt, changed = _fix_punctuation_text(txt)
            if changed:
                if is_tail:
                    elem.tail = new_txt
                else:
                    elem.text = new_txt
                p_cnt += changed
        if p_cnt:
            result.punctuation_fixed += p_cnt
            para_changed = True
            if len(result.samples) < max_samples:
                result.samples.append(
                    TypographyChange(
                        category="punctuation",
                        before=_compact_preview(before_punct),
                        after=_compact_preview(_elem_text(p_elem)),
                        chapter_title=chapter_title,
                    )
                )

    if options.yoficate and _CYRILLIC_RE.search(_elem_text(p_elem)):
        before_yo = _elem_text(p_elem)
        yo_cnt = 0
        for is_tail, elem in _iter_text_slots(p_elem):
            txt = elem.tail if is_tail else elem.text
            if not txt:
                continue
            new_txt, changed = _yoficate_text(txt)
            if changed:
                if is_tail:
                    elem.tail = new_txt
                else:
                    elem.text = new_txt
                yo_cnt += changed
        if yo_cnt:
            result.yoficated_words += yo_cnt
            para_changed = True
            if len(result.samples) < max_samples:
                result.samples.append(
                    TypographyChange(
                        category="yoficate",
                        before=_compact_preview(before_yo),
                        after=_compact_preview(_elem_text(p_elem)),
                        chapter_title=chapter_title,
                    )
                )

    if para_changed:
        result.paragraphs_modified += 1


def _walk_body_container(
    elem,
    options: TypographyOptions,
    chapter_title: str,
    result: TypographyResult,
    max_samples: int,
    *,
    allow_merge: bool = True,
) -> None:
    tag = _local_tag(elem)
    if tag in _SKIP_CONTAINERS:
        return
    if tag == "section":
        sec_title = _section_title(elem) or chapter_title
        if options.merge_ocr_paragraphs and allow_merge:
            _merge_ocr_in_section(elem, sec_title, result, max_samples)
        for child in list(elem):
            _walk_body_container(child, options, sec_title, result, max_samples, allow_merge=allow_merge)
        return
    if tag == "p":
        _process_paragraph_text(elem, options, chapter_title, result, max_samples)
        return
    child_allow_merge = allow_merge and (tag not in _NO_MERGE_CONTAINERS)
    for child in list(elem):
        _walk_body_container(child, options, chapter_title, result, max_samples, allow_merge=child_allow_merge)


def apply_fb2_typography(
    xml_bytes: bytes,
    options: TypographyOptions | None = None,
    *,
    max_samples: int = 60,
) -> TypographyResult:
    """Применяет выбранные правила типографики к FB2 XML и возвращает результат + статистику."""
    opts = options if isinstance(options, TypographyOptions) else TypographyOptions()
    if not xml_bytes or not opts.any_enabled():
        return TypographyResult(xml_bytes=bytes(xml_bytes or b""))

    root = _parse_fb2_root(xml_bytes)
    if root is None:
        return TypographyResult(xml_bytes=bytes(xml_bytes))

    result = TypographyResult(xml_bytes=bytes(xml_bytes))
    for child in list(root):
        if _local_tag(child) != "body":
            continue
        body_name = (child.attrib.get("name") or "").strip().lower()
        if body_name in _NOTES_BODY_NAMES:
            continue
        _walk_body_container(child, opts, "", result, max(0, int(max_samples)))

    if result.total_changes > 0:
        result.xml_bytes = serialize_fb2_root(root)
    return result


def preview_fb2_typography(
    xml_bytes: bytes,
    options: TypographyOptions | None = None,
    *,
    max_samples: int = 60,
) -> TypographyResult:
    """Анализирует FB2 XML и возвращает статистику и образцы изменений без мутации исходных байт."""
    return apply_fb2_typography(xml_bytes, options=options, max_samples=max_samples)
