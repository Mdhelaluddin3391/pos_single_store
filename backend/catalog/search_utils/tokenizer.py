import re
from .synonyms import STOP_WORDS, COMMON_PLURALS, UNIT_PATTERN


def normalize_units(text):
    """
    Standardizes numbers and units with a single space.
    e.g. '1kg' -> '1 kg', '500ML' -> '500 ml', '1ltr' -> '1 l'
    """
    if not text:
        return ''
    
    def _repl(match):
        num = match.group(1)
        unit = match.group(2).lower()
        if unit in ['kg', 'kgs']:
            unit = 'kg'
        elif unit in ['g', 'gm', 'gms', 'gram', 'grams']:
            unit = 'g'
        elif unit in ['l', 'ltr', 'litre', 'liter', 'litres', 'liters']:
            unit = 'l'
        elif unit in ['ml']:
            unit = 'ml'
        elif unit in ['pc', 'pcs']:
            unit = 'pc'
        return f"{num} {unit}"

    return UNIT_PATTERN.sub(_repl, text)


def clean_search_term(term):
    """Normalize input term removing punctuation, tabs and excess spaces."""
    if not term:
        return ''
    # Guard against oversized search payloads (max 200 chars)
    term = str(term)[:200]
    cleaned = re.sub(r'[\r\n\t]+', ' ', term.strip().lower())
    cleaned = re.sub(r'[,;:!?\(\)\[\]"\'\/]+', ' ', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned


def extract_search_tokens(q):
    """
    Smart query pre-processor:
    1. Normalizes units ('1kg' -> '1 kg')
    2. Cleans punctuation
    3. Converts plurals to singular forms ('eggs' -> 'egg')
    4. Strips stop words if multiple terms exist ('oil for cooking' -> 'oil cooking')
    """
    if not q:
        return [], ''

    normalized = normalize_units(str(q))
    clean_q = clean_search_term(normalized)
    if not clean_q:
        return [], ''

    raw_tokens = clean_q.split()
    tokens = []
    for token in raw_tokens:
        # Check plural stemming
        singular = COMMON_PLURALS.get(token, token)
        tokens.append(singular)

    # Filter stop words only if we have more than 1 token and removing doesn't empty the list
    if len(tokens) > 1:
        filtered = [t for t in tokens if t not in STOP_WORDS]
        if filtered:
            tokens = filtered

    return tokens, clean_q
