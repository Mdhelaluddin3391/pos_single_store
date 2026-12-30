import re
from datetime import datetime, date

def parse_indian_date(date_val):
    """
    Parses a date string in various formats into a datetime.date object.
    Supports Indian formats first:
      - DD-MM-YYYY (e.g. 25-10-2026)
      - DD/MM/YYYY (e.g. 25/10/2026)
      - DD.MM.YYYY (e.g. 25.10.2026)
      - YYYY-MM-DD (e.g. 2026-10-25)
      - ISO datetime strings (e.g. 2026-10-25T14:30:00Z)
    Returns: datetime.date or None
    """
    if not date_val:
        return None
    if isinstance(date_val, date) and not isinstance(date_val, datetime):
        return date_val
    if isinstance(date_val, datetime):
        return date_val.date()

    val_str = str(date_val).strip()
    if not val_str:
        return None

    # Check for DD-MM-YYYY, DD/MM/YYYY, DD.MM.YYYY
    match_dmy = re.match(r'^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$', val_str)
    if match_dmy:
        d, m, y = int(match_dmy.group(1)), int(match_dmy.group(2)), int(match_dmy.group(3))
        try:
            return date(y, m, d)
        except ValueError:
            return None

    # Check for YYYY-MM-DD or YYYY/MM/DD
    match_ymd = re.match(r'^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})', val_str)
    if match_ymd:
        y, m, d = int(match_ymd.group(1)), int(match_ymd.group(2)), int(match_ymd.group(3))
        try:
            return date(y, m, d)
        except ValueError:
            return None

    # Fallback to standard dateutil / datetime parsers
    for fmt in ('%d-%m-%Y', '%d/%m/%Y', '%Y-%m-%d', '%d-%b-%Y', '%d %b %Y'):
        try:
            return datetime.strptime(val_str, fmt).date()
        except ValueError:
            pass

    return None
