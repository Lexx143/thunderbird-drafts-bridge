# Contributing / Как помочь

A synthetic MIME message or a mock command can usually reproduce a problem. Open an issue with the smallest
synthetic example, expected result and actual result. Include the OS,
Python version and release tag. For sensitive reports see [Security](SECURITY.md).

Use a fake mailbox in tests. Explain new permissions and cover recipient and attachment changes. Keep sending and deleting out of the bridge.

Run these checks in a fresh checkout after [setup](README.md). If you change
user-facing behavior, include the regression test and both README updates in
the same pull request. Keep the change focused. Contributions use [MIT](LICENSE).

```sh
python3 -m unittest discover -s tests
node --test tests/bridge.test.js
node --check extension/experiments/agentFolders/parent.js
python3 scripts/build.py
```

## По-русски

Вымышленное письмо или тестовая команда помогут повторить ошибку. Укажите версию проекта, систему, версию
Python, что ожидали и что получили. Примеры нужны вымышленные.
О проблемах безопасности читайте в [SECURITY.md](SECURITY.md).

Для тестов нужна имитация почтового ящика. Обоснуйте новые права, проверьте адресатов и вложения. Не добавляйте отправку и удаление.

[Установите проект](README.ru.md) в чистом каталоге и запустите проверки выше.
Если меняете поведение, добавьте тест и поправьте оба README в том же PR.
Присылайте изменения на условиях [MIT](LICENSE).
