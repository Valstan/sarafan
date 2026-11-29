"""Пометка «не из нашего района» в подписи публикации (P229).

**Заказ владельца 28.11:** «Читатель должен видеть, что материал не местный».
Пост из чужого источника выходит с подписью «Рассказали в <название>», а
название чужой группы может выглядеть нашей («Стрельский сельский Дом
Культуры» из Вадского района в ленте Опаринского). Поэтому к подписи
дописывается пометка с названием чужого района.

Проверяем, что пометка **доезжает до текста поста** (а не остаётся в коде
волны) и что подпись остаётся в одной строке: разборщик фактчека берёт
название источника до конца строки.
"""

from modules.publisher.bulletin_builder import BulletinBuilder
from modules.publisher.daily_digest import DigestItem


def _post(owner_id: int = -205258796, post_id: int = 3400) -> dict:
    return {
        "owner_id": owner_id,
        "id": post_id,
        "text": "Вчера в нашем Стрельском сельском Доме культуры прошёл концерт.",
        "likes": {"count": 0},
        "comments": {"count": 0},
        "reposts": {"count": 0},
    }


def test_bulletin_shows_source_with_foreign_note():
    """Пометка видна читателю в тексте поста."""
    b = BulletinBuilder(header="", hashtags=["культура"], max_text_length=4096)
    r = b.build_bulletin(
        [_post()],
        group_names={
            "205258796": "Стрельский сельский Дом Культуры — " "не из нашего района (Вадский район)"
        },
    )
    assert "Рассказали в Стрельский сельский Дом Культуры" in r.text
    assert "не из нашего района (Вадский район)" in r.text
    # Подпись — одна строка: отдельная строка-пометка стала бы пересказом
    # следующего пункта сборника.
    assert r.text.count("не из нашего района") == 1
    assert "Рассказали в Стрельский сельский Дом Культуры — не из нашего района" in r.text


def test_bulletin_without_note_keeps_plain_signature():
    """Свой источник — подпись прежняя, без пометки."""
    b = BulletinBuilder(header="", hashtags=["культура"], max_text_length=4096)
    r = b.build_bulletin([_post()], group_names={"205258796": "Опаринская искра"})
    assert "Рассказали в Опаринская искра" in r.text
    assert "не из нашего района" not in r.text


def test_digest_item_carries_foreign_note():
    """Вечерний сборник — тот же формат подписи."""
    item = DigestItem(
        text="Концерт ко Дню матери в Стрельском СДК.",
        source_name="Стрельский сельский Дом Культуры — не из нашего района (Вадский район)",
    )
    rendered = item.render()
    assert "Рассказали в Стрельский сельский Дом Культуры" in rendered
    assert "не из нашего района (Вадский район)" in rendered
