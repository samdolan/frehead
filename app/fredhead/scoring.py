import re


def score_prompt(prompt_text: str) -> float:
    text = prompt_text.strip()
    if not text:
        return 0.0

    lowered = text.lower()
    score = 0.0

    length = len(text)
    if 120 <= length <= 1200:
        score += 35.0
    elif 60 <= length < 120:
        score += 20.0
    elif 1200 < length <= 2200:
        score += 15.0
    else:
        score += 8.0

    structure_keywords = (
        "context",
        "goal",
        "constraints",
        "requirements",
        "output",
        "format",
        "steps",
    )
    score += min(28.0, sum(4.0 for keyword in structure_keywords if keyword in lowered))

    if "\n" in text:
        score += 8.0
    if "-" in text or "*" in text or re.search(r"\d+\.", text):
        score += 6.0
    if any(term in lowered for term in ("json", "table", "schema", "markdown")):
        score += 8.0
    if "example" in lowered:
        score += 6.0
    if any(token in lowered for token in ("must", "do not", "avoid")):
        score += 5.0
    if "success criteria" in lowered or "acceptance criteria" in lowered:
        score += 4.0

    return round(min(100.0, score), 2)
