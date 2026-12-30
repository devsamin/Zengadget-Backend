from django.db import models
from pgvector.django import VectorField

EMBEDDING_SIZE = 768


class KnowledgeChunk(models.Model):
    """
    One searchable piece of store knowledge (a product, a policy, a FAQ answer) with its meaning
    as a vector. Built from the store's own data by `knowledge.sync()`; never edited by hand.

    Prices and stock are left out on purpose: they are read live when a chunk is found.
    """

    key = models.CharField(max_length=80, unique=True)  # "product:12", "returns:0"
    title = models.CharField(max_length=200)
    url = models.CharField(max_length=300, blank=True)
    text = models.TextField()
    product = models.ForeignKey(
        "catalog.Product", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    # Hash of the text and the embedding model: only changed chunks are embedded again.
    content_hash = models.CharField(max_length=40)
    embedding = VectorField(dimensions=EMBEDDING_SIZE)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["key"]

    def __str__(self):
        return self.title
