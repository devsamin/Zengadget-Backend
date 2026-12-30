from rest_framework import serializers


class ChatSerializer(serializers.Serializer):
    conversation_id = serializers.UUIDField(help_text="A random UUID the browser creates per conversation.")
    message = serializers.CharField(max_length=800)
