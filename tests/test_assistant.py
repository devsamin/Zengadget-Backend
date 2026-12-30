"""The shopping assistant. Fake models only: these tests never call Gemini or Tavily."""

import json
import re
import uuid

import pytest
from django.db import connection
from django.urls import reverse
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult

from apps.assistant import embeddings, graph, knowledge, services, tasks, tools
from apps.assistant.models import EMBEDDING_SIZE, KnowledgeChunk
from apps.assistant.prompt import system_prompt
from apps.catalog.models import Product
from apps.content.models import StoreSettings
from apps.orders.models import Order
from tests.conftest import add_to_cart, checkout, client_for

URL = "/api/v1/assistant/chat/"
WORDS = ["headphones", "power", "return", "warranty", "delivery", "bank", "sony", "anker", "privacy"]


def fake_vector(text: str) -> list[float]:
    """Texts that share known words point the same way."""
    vector = [0.0] * EMBEDDING_SIZE
    vector[-1] = 0.05
    for word in re.findall(r"[a-z]+", text.lower()):
        if word in WORDS:
            vector[WORDS.index(word)] = 1.0
    return vector


@pytest.fixture(autouse=True)
def fake_embeddings(monkeypatch):
    embedded = []

    def embed(texts, timeout):
        embedded.extend(texts)
        # The API's own prefix ("search result") must not count as content.
        return [fake_vector(t.split(" | ", 1)[1]) for t in texts]

    monkeypatch.setattr(embeddings, "_embed", embed)
    return embedded


class FakeModel(BaseChatModel):
    """Says its lines one after another and remembers what it was sent."""

    lines: list
    seen: list = []
    tool_names: list = []

    @property
    def _llm_type(self):
        return "fake"

    def _next(self, messages):
        self.seen.append(messages)
        line = self.lines.pop(0)
        if isinstance(line, Exception):
            raise line
        return line

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=self._next(messages))])


class StreamingFakeModel(FakeModel):
    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        line = self._next(messages)
        calls = [
            {"name": c["name"], "args": json.dumps(c["args"]), "id": c["id"], "index": 0}
            for c in line.tool_calls
        ]
        for i, piece in enumerate(re.findall(r"\S+\s*", line.text) or [""]):
            chunk = AIMessageChunk(piece, tool_call_chunks=calls if i == 0 else [])
            yield ChatGenerationChunk(message=chunk)


def call(name, **args):
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": uuid.uuid4().hex}])


@pytest.fixture
def model(monkeypatch):
    fake = StreamingFakeModel(lines=[], seen=[], tool_names=[])

    def chat_model(available):
        fake.tool_names.append([t.name for t in available])
        return fake

    monkeypatch.setattr(graph, "chat_model", chat_model)
    return fake


def ask(client, message, conversation_id=None):
    response = client.post(
        URL, {"conversationId": str(conversation_id or uuid.uuid4()), "message": message}, format="json"
    )
    assert response.status_code == 200, response.content
    body = b"".join(response.streaming_content).decode()
    return [
        (event.split("\n")[0].removeprefix("event: "), json.loads(event.split("\ndata: ")[1]))
        for event in body.strip().split("\n\n")
    ]


# ---------------------------------------------------------------------------
# Knowledge base
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_sync_embeds_only_what_changed(store, fake_embeddings):
    first = knowledge.sync()
    assert first["updated"] == first["total"] == KnowledgeChunk.objects.count()
    fake_embeddings.clear()

    assert knowledge.sync()["updated"] == 0
    assert fake_embeddings == []

    Product.objects.filter(slug="sony-xm4").update(description="Now with a longer cable.")
    assert knowledge.sync()["updated"] == 1
    assert "longer cable" in fake_embeddings[0]


@pytest.mark.django_db
def test_price_changes_need_no_new_index(store, fake_embeddings):
    knowledge.sync()
    fake_embeddings.clear()
    Product.objects.filter(slug="sony-xm4").update(sale_price=25000, stock=0)

    assert knowledge.sync()["updated"] == 0
    [passage] = [p for p in knowledge.search("sony headphones") if p.url == "/products/sony-xm4"]
    assert "৳25,000" in passage.text
    assert "OUT OF STOCK" in passage.text


@pytest.mark.django_db
def test_hidden_products_are_never_found(store):
    knowledge.sync()
    Product.objects.filter(slug="sony-xm4").update(status=Product.Status.DRAFT)

    assert "/products/sony-xm4" not in [p.url for p in knowledge.search("sony headphones")]
    assert knowledge.sync()["removed"] == 1


@pytest.mark.django_db
def test_policies_are_found_and_long_ones_are_split(store):
    settings = StoreSettings.load()
    settings.return_policy = "\n\n".join(["Return within 7 days. " * 20] * 6)
    settings.save()
    knowledge.sync()

    assert KnowledgeChunk.objects.filter(key__startswith="returns:").count() > 1
    assert "/returns" in [p.url for p in knowledge.search("return")]


@pytest.mark.django_db
def test_scheduled_sync_does_nothing_without_a_key(store, settings):
    settings.ASSISTANT_ENABLED = False
    assert tasks.sync_knowledge() is None
    assert KnowledgeChunk.objects.count() == 0


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_product_search_filters_and_finds_by_meaning(store):
    knowledge.sync()
    assert "/products/sony-xm4" in tools.search_products.invoke({"query": "sony"})
    # No product is called "bank for my anker", but one is close in meaning.
    assert "/products/anker-powercore" in tools.search_products.invoke({"query": "bank for my anker power"})
    assert "/products/sony-xm4" not in tools.search_products.invoke({"query": "sony", "max_price": 20000})
    assert "No matching" in tools.search_products.invoke({"brand": "Nokia"})


@pytest.mark.django_db
def test_orders_belong_to_the_signed_in_customer_only(store, auth_client, user, make_user):
    add_to_cart(auth_client, store.bank)
    order = Order.objects.get(number=checkout(auth_client).json()["order"]["id"])
    other = make_user(email="other@example.com", phone="01822222222")

    def orders(user_id):
        return tools.my_orders.invoke({}, {"configurable": {"user_id": user_id}})

    assert order.number in orders(user.pk)
    assert order.number not in orders(other.pk)
    assert "not signed in" in orders(None)
    # What goes to the AI provider holds no contact details.
    assert order.ship_phone not in orders(user.pk)
    assert order.ship_address not in orders(user.pk)


def test_the_model_cannot_choose_whose_orders_it_sees():
    assert tools.my_orders.tool_call_schema.model_json_schema().get("properties", {}) == {}


def test_web_search_is_offered_only_with_a_key(settings):
    assert tools.web_search in tools.available_tools()
    settings.TAVILY_API_KEY = ""
    assert tools.web_search not in tools.available_tools()


# ---------------------------------------------------------------------------
# Conversations. The graph runs in its own threads, so rows must really be committed.
# ---------------------------------------------------------------------------
@pytest.mark.django_db(transaction=True)
def test_answer_is_streamed_with_product_cards(store, api_client, model):
    knowledge.sync()
    model.lines = [
        call("search_products", query="sony"),
        AIMessage("Take the [Sony XM4](/products/sony-xm4)."),
    ]

    events = ask(api_client, "Good headphones?")

    assert [e for e, _ in events] == ["status", "status", "delta", "delta", "delta", "delta", "done"]
    assert "".join(d["text"] for e, d in events if e == "delta") == events[-1][1]["text"]
    assert events[1][1] == {"step": "search_products"}
    done = events[-1][1]
    assert done["text"] == "Take the [Sony XM4](/products/sony-xm4)."
    assert [(p["slug"], p["price"]) for p in done["products"]] == [("sony-xm4", 29990)]
    assert "/products/sony-xm4" in model.seen[0][0].content  # knowledge came before the first call
    assert "৳29,990" in model.seen[1][-1].content  # and the tool's result after it


@pytest.mark.django_db(transaction=True)
def test_answer_in_one_piece_is_not_lost(store, api_client, monkeypatch):
    model = FakeModel(lines=[AIMessage("All at once.")], seen=[])
    monkeypatch.setattr(graph, "chat_model", lambda tools: model)
    assert ask(api_client, "hi")[-1][1]["text"] == "All at once."


@pytest.mark.django_db(transaction=True)
def test_made_up_and_foreign_links_are_removed(store, api_client, model, monkeypatch):
    class Page:
        def raise_for_status(self): ...

        def json(self):
            return {"results": [{"title": "Specs", "url": "https://specs.example/xm4", "content": "LDAC"}]}

    monkeypatch.setattr(tools.requests, "post", lambda *a, **k: Page())
    model.lines = [
        call("web_search", query="xm4 ldac"),
        AIMessage(
            "[A](/products/not-real) [B](https://evil.example/x) [C](//evil.example) "
            "[D](javascript:alert) [E](https://specs.example/xm4) [F](/returns)"
        ),
    ]

    done = ask(api_client, "LDAC?")[-1][1]

    assert done["text"] == "A B C D [E](https://specs.example/xm4) [F](/returns)"
    assert done["sources"] == [{"title": "Specs", "url": "https://specs.example/xm4"}]
    assert done["products"] == []


@pytest.mark.django_db(transaction=True)
def test_conversation_continues_but_only_for_its_owner(store, api_client, user, model):
    conversation = uuid.uuid4()
    model.lines = [AIMessage("Hello!"), AIMessage("Again!"), AIMessage("New!")]

    ask(client_for(user), "My first question", conversation)
    ask(client_for(user), "And another", conversation)
    ask(api_client, "Guest with the same id", conversation)

    assert [m.text for m in model.seen[1][1:]] == ["My first question", "Hello!", "And another"]
    assert [m.text for m in model.seen[2][1:]] == ["Guest with the same id"]


@pytest.mark.django_db(transaction=True)
def test_tool_loop_ends(store, api_client, model):
    model.lines = [call("my_orders") for _ in range(graph.MAX_TOOL_ROUNDS)] + [AIMessage("Enough.")]
    assert ask(api_client, "orders?")[-1][1]["text"] == "Enough."
    assert model.tool_names[-1] == []


@pytest.mark.django_db(transaction=True)
def test_failures_are_explained_without_details(store, api_client, model, monkeypatch):
    # A failing knowledge search or tool is survivable ...
    def broken(*args, **kwargs):
        raise ConnectionError("secret-host")

    monkeypatch.setattr(embeddings, "_embed", broken)
    monkeypatch.setattr(tools.requests, "post", broken)
    model.lines = [call("web_search", query="x"), AIMessage("From memory.")]
    assert ask(api_client, "hi")[-1][1]["text"] == "From memory."

    # ... a failing model is not, and the slot is free again afterwards.
    for _ in range(5):
        model.lines = [RuntimeError("secret-key-123")]
        event, data = ask(api_client, "hi")[-1]
        assert (event, data["code"]) == ("error", "failed")
        assert "secret" not in json.dumps(data)


@pytest.mark.django_db(transaction=True)
def test_daily_and_parallel_limits(store, api_client, model, settings):
    model.lines = [AIMessage("One.")]
    settings.ASSISTANT_DAILY_LIMIT = 1
    assert ask(api_client, "hi")[-1][0] == "done"
    assert ask(api_client, "hi")[-1][1]["code"] == "daily_limit"

    held = [services._slots.acquire(blocking=False) for _ in range(settings.ASSISTANT_MAX_PARALLEL)]
    try:
        assert ask(api_client, "hi")[-1][1]["code"] == "busy"
    finally:
        for _ in held:
            services._slots.release()


@pytest.mark.django_db(transaction=True)
def test_no_database_connection_is_left_open(store, api_client, model):
    def connections():
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()")
            return cursor.fetchone()[0]

    before = connections()
    for _ in range(3):
        model.lines = [call("search_products", query="sony"), AIMessage("Done.")]
        ask(api_client, "hi")
    assert connections() <= before


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_endpoint_validates_and_can_be_switched_off(api_client, settings):
    chat = {"conversationId": str(uuid.uuid4()), "message": "hi"}
    for bad in ({**chat, "message": " "}, {**chat, "message": "x" * 801}, {**chat, "conversationId": "1"}):
        assert api_client.post(URL, bad, format="json").status_code == 400

    settings.ASSISTANT_ENABLED = False
    response = api_client.post(URL, chat, format="json")
    assert (response.status_code, response.json()["error"]["code"]) == (503, "assistant_off")


@pytest.mark.django_db
def test_storefront_knows_whether_to_show_the_chat(store, api_client, settings):
    url = reverse("content:public-settings")
    assert api_client.get(url).json()["assistant"] is True
    settings.ASSISTANT_ENABLED = False
    assert api_client.get(url).json()["assistant"] is False


@pytest.mark.django_db
def test_prompt_holds_live_store_facts(store):
    text = system_prompt("", message="hi", signed_in=False)
    assert "৳70 inside Dhaka" in text
    assert "headphones: Headphones" in text
    assert "a guest" in text


@pytest.mark.parametrize(
    ("message", "language"),
    [
        ("Suggest earbuds under ৳3,000", "Answer in English"),  # ৳ is a Bangla character
        ("What is the ETA for my order?", "Answer in English"),
        ("power bank er dam koto?", "Answer in Banglish"),
        ("দাম কত?", "Answer in বাংলা"),
        ("XM4 এর দাম", "Answer in বাংলা"),
    ],
)
@pytest.mark.django_db
def test_prompt_names_the_language_of_the_answer(store, message, language):
    prompt = system_prompt("", message=message, signed_in=False)
    assert language in prompt.split("\nLanguage\n")[1]


@pytest.mark.django_db
def test_named_products_always_get_the_right_link(store):
    Product.objects.filter(slug="sony-xm4").update(name="Sony XM4")
    Product.objects.filter(slug="anker-powercore").update(name="Sony XM4 Pro")

    def check(text):
        text, products = services._check_links(text, [])
        return text, [p.slug for p in products]

    link, pro = "[Sony XM4](/products/sony-xm4)", "[Sony XM4 Pro](/products/anker-powercore)"
    assert check("[Sony XM4](/products/sony-xm-4)") == (link, ["sony-xm4"])  # mistyped
    assert check("- **Sony XM4**: ৳29,990. The Sony XM4 is good.") == (
        f"- {link}: ৳29,990. The Sony XM4 is good.",
        ["sony-xm4"],
    )
    assert check("Sony XM4 Pro") == (pro, ["anker-powercore"])  # not the shorter name inside it
    assert check(f"{pro} or Sony XM4") == (f"{pro} or {link}", ["anker-powercore", "sony-xm4"])
    assert check("Sony XM45") == ("Sony XM45", [])

    Product.objects.filter(slug="sony-xm4").update(status=Product.Status.DRAFT)
    assert check("Sony XM4") == ("Sony XM4", [])
