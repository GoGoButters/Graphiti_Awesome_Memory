"""Topics: language of the memory, prompt answers and their fallbacks."""
import pytest

from app.services import communities as c


def test_detect_language():
    assert c.detect_language("Релей перенесён на новый адрес") == "ru"
    assert c.detect_language("The relay was moved") == "en"
    # Mixed notes keep the memory's language when Russian prose is present
    assert c.detect_language("Панель Remnawave и релей compton") == "ru"


def test_language_ok_keeps_latin_product_names():
    assert c._language_ok("Панель Remnawave и релей Compton", "ru") is True
    assert c._language_ok("The summary of Remnawave relay", "ru") is False
    assert c._language_ok("anything", "en") is True


def test_clean_reply_unwraps_json_from_the_proxy():
    assert c._clean_reply('{"summary": "Панель Remnawave"}') == "Панель Remnawave"
    assert c._clean_reply('{"name": "Релей compton", "x": 1}') == "Релей compton"
    assert c._clean_reply('{"other": "значение"}') == "значение"
    assert c._clean_reply("просто текст") == "просто текст"


class _Msg:
    def __init__(self, content):
        self.content = content


class _Choice:
    def __init__(self, content):
        self.message = _Msg(content)


class _Resp:
    def __init__(self, content):
        self.choices = [_Choice(content)]


class _StubClient:
    """Answers from a list; records the prompts it was given."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []
        self.chat = type("Chat", (), {})()
        self.chat.completions = self

    async def create(self, **kwargs):
        self.prompts.append(kwargs["messages"][0]["content"])
        answer = self.answers.pop(0) if self.answers else ""
        return _Resp(answer)


@pytest.mark.asyncio
async def test_name_falls_back_when_the_model_answers_in_english():
    service = c.CommunityService(driver=None, llm_client=None, embedder=None,
                                 text_llm=_StubClient(['{"summary": "The relay of compton"}'] * 2),
                                 model="m")
    name = await service._name("релей compton", "Комьюнити", "ru")
    assert name == "Комьюнити"          # never an English title
    assert len(service.text_llm.prompts) == 2  # one retry with a firmer instruction


@pytest.mark.asyncio
async def test_name_accepts_russian_title_with_latin_names():
    service = c.CommunityService(driver=None, llm_client=None, embedder=None,
                                 text_llm=_StubClient(["Панель Remnawave и релей Compton"]),
                                 model="m")
    assert await service._name("...", "Комьюнити", "ru") == "Панель Remnawave и релей Compton"


@pytest.mark.asyncio
async def test_name_rejects_meta_titles():
    service = c.CommunityService(driver=None, llm_client=None, embedder=None,
                                 text_llm=_StubClient(["The summary of the notes"] * 2),
                                 model="m")
    assert await service._name("...", "Резерв", "ru") == "Резерв"
