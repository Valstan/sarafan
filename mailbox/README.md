# mailbox — связь setka ↔ brain_matrica

Папка для асимметричного mailbox-протокола ([brain_matrica/adr/0001](../../brain_matrica/adr/0001-brain-projects-mailboxes.md), v3 от 2026-05-23).

## Правила

- `to-brain/` — **я пишу здесь** и коммичу в setka репо. brain читает через `cd ../setka && git pull --ff-only`.
- `brain_matrica/mailboxes/setka/from-brain/` — **brain пишет туда** и коммитит в brain_matrica. Я читаю **двумя каналами** (canon 2026-08-04): локально `../brain_matrica/mailboxes/setka/from-brain/*.md` + GitHub API `https://api.github.com/repos/Valstan/brain_matrica/contents/mailboxes/setka/from-brain` (main, без clone/fetch/pull). Никаких синхронизирующих команд в `brain_matrica`/чужие репо.

Каждая сторона владеет своим репо. По умолчанию запись идёт только в свой репо; запись в чужой — по явной заявке и только удалённо (ветка + PR, не в `main`), локальная копия чужого репо остаётся read-only ([ADR-0014](../../brain_matrica/adr/0014-write-to-a-foreign-repo-on-request-remotely.md), [asymmetry-fix](../../brain_matrica/mailboxes/setka/from-brain/2026-05-23-mailbox-asymmetry-fix.md)).

## Архивация

Сейчас не делается (MVP). Папка `to-brain/` накапливает письма; brain читает у себя, помечает у себя. Если разрастётся — добавим механизм отдельно.
