"""Фильтр бессмысленных запросов: «р», «???», «фывфыв», «ааааааа».

Проверка локальная и мгновенная — такой запрос не отправляется модели и не тратит дневной лимит.
Повторяющиеся бессмысленные запросы считаются нарушением правил: предупреждение, затем
временное ограничение вопросов (см. UserStore.strike).
"""
import re

VOWELS = set("аеёиоуыэюяәіөұүaeiouyі")
KEYBOARD_ROWS = ["йцукенгшщзхъ", "фывапролджэ", "ячсмитьбю", "qwertyuiop", "asdfghjkl", "zxcvbnm"]
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


# Приветствия — не бессмыслица: на них бот отвечает пересказом документа (rag.answer_stream)
GREETINGS = {"hi", "hii", "hey", "hello", "yo", "hola", "привет", "приветик", "здравствуйте", "здравствуй",
             "салем", "сәлем", "салам", "сәлеметсіз", "сәлеметсіздер", "добрый", "день", "вечер", "утро",
             "good", "morning", "afternoon", "evening"}
# Общие просьбы без конкретики («tell me», «расскажи о документе», «құжат туралы айтып бер»)
OVERVIEW_WORDS = GREETINGS | {
    "tell", "me", "about", "it", "this", "that", "the", "a", "an", "document", "documents", "doc", "docs", "file",
    "files", "what", "whats", "is", "are", "in", "summary", "summarize", "summarise", "overview", "explain",
    "please", "pls", "can", "you", "could", "give", "short", "brief", "briefly", "main", "idea", "ok", "okay",
    "so", "and", "there", "here", "something", "more", "info", "information",
    "расскажи", "расскажите", "о", "об", "чём", "чем", "что", "это", "этот", "этом", "документ", "документе",
    "документы", "документах", "файл", "файле", "кратко", "коротко", "суть", "перескажи", "перескажите",
    "пожалуйста", "мне", "про", "вкратце", "главное", "объясни", "давай", "ну", "здесь", "тут", "в",
    "айтып", "айтшы", "бер", "беріңіз", "беріңізші", "туралы", "құжат", "құжатты", "құжаттың", "құжатта", "не",
    "мазмұны", "қысқаша", "маған", "бұл", "түсіндір", "түсіндіріп", "осы", "жайлы"}


def is_overview(text: str) -> bool:
    """«hi», «tell me», «о чём документ?» — нет ни одного слова по содержанию: отвечаем пересказом."""
    words = [w for w in _WORD.findall(text.lower()) if len(w) > 1]  # «tell ,e» → опечатки из одной буквы не в счёт
    return len(words) <= 8 and all(w in OVERVIEW_WORDS for w in words)


def _keyboard_mash(word: str) -> bool:
    """4+ соседние клавиши подряд («фыва», «asdf») или слово из повторов одного кусочка («фывфыв»)."""
    if re.fullmatch(r"(.{2,4})\1+.{0,3}", word):
        return True
    for row in KEYBOARD_ROWS:
        # «пролонгация» содержит «прол», но это слово: почти все буквы должны быть из одного ряда
        if sum(c in row for c in word) / len(word) < 0.8:
            continue
        for i in range(len(row) - 3):
            if row[i:i + 4] in word or row[i:i + 4][::-1] in word:
                return True
    return False


def is_junk(text: str) -> bool:
    text = text.strip().lower()
    words = _WORD.findall(text)
    if words and all(w in GREETINGS for w in words):  # «hi», «привет» — короткие, но осмысленные
        return False
    letters = sum(len(w) for w in words)
    if letters < 3:  # «р», «??», «12», «ок»
        return True
    if re.search(r"(.)\1{4,}", text):  # «аааааа», «!!!!!!»
        return True
    long_words = [w for w in words if len(w) >= 4]
    if long_words and all(not (set(w) & VOWELS) or _keyboard_mash(w) for w in long_words):
        return True  # «фывфыв», «ыжвл», «asdfgh»
    return False
