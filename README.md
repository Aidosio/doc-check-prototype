# Прототип проверки документов

Сверяет заявку, накладную (З-2 или ТТН) и счёт. Сейчас здесь тестовый набор (день 2): генератор 24 комплектов и проверка ключа ответов.

## Запуск
1. Python 3.10+, `pip install -r requirements.txt`
2. poppler: Windows — https://github.com/oschwartz10612/poppler-windows/releases (папку bin в PATH); Mac — `brew install poppler`; Linux — `sudo apt install poppler-utils`
3. `python check_kits.py` — должно быть «Комплектов: 24 … Замечаний: 0»
4. `python make_kits.py` — пересобрать kits/ (seed фиксирован, результат тот же)

План: plan_prototipa.md. Источники и лицензии: SOURCES.md. Все компании в комплектах вымышленные.
