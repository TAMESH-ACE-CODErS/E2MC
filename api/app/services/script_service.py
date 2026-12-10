"""Script metrics: word count and estimated narration duration."""

WORDS_PER_SECOND = 2.5


def script_metrics(content: str) -> tuple[int, float]:
    words = len(content.split())
    return words, round(words / WORDS_PER_SECOND, 1)
