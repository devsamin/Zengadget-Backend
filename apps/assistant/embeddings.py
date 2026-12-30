"""
Turns text into vectors with the Gemini embedding API.

A plain HTTP call: the background worker needs only this, and loading the full Google and
LangChain libraries there would cost about 100 MB of memory per process.
"""

import requests
from django.conf import settings

from .models import EMBEDDING_SIZE

URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:batchEmbedContents"
BATCH_SIZE = 50


def _embed(texts: list[str], timeout: int) -> list[list[float]]:
    model = settings.GEMINI_EMBEDDING_MODEL
    vectors = []
    for start in range(0, len(texts), BATCH_SIZE):
        response = requests.post(
            URL.format(model),
            headers={"x-goog-api-key": settings.GEMINI_API_KEY},
            json={
                "requests": [
                    {
                        "model": f"models/{model}",
                        "content": {"parts": [{"text": text}]},
                        "outputDimensionality": EMBEDDING_SIZE,
                    }
                    for text in texts[start : start + BATCH_SIZE]
                ]
            },
            timeout=timeout,
        )
        response.raise_for_status()
        vectors += [item["values"] for item in response.json()["embeddings"]]
    return vectors


# gemini-embedding-2 takes the task as part of the text; questions and documents differ.
def embed_documents(documents: list[tuple[str, str]]) -> list[list[float]]:
    return _embed([f"title: {title} | text: {text}" for title, text in documents], timeout=60)


def embed_question(question: str) -> list[float]:
    return _embed([f"task: search result | query: {question}"], timeout=6)[0]
