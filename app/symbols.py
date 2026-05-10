"""AlKa ticker → Tradovate contract symbol translation."""
import logging
from config.settings import SYMBOL_MAP

log = logging.getLogger(__name__)


def to_trvt_symbol(alka_ticker: str) -> str:
    """
    Map an AlKa ticker (e.g. 'MES1!') to a Tradovate contract code
    (e.g. 'MESM6').

    If unmapped, returns the input unchanged and logs a warning. Update
    SYMBOL_MAP in .env on each quarterly contract roll.
    """
    out = SYMBOL_MAP.get(alka_ticker, alka_ticker)
    if out == alka_ticker and alka_ticker not in SYMBOL_MAP:
        log.warning(f"unmapped ticker '{alka_ticker}' — passing through")
    return out
