# Реализация плана Twilio

[Исходный аудит](2026-12-22-twilio-api.md) и [реестр](2026-12-22-twilio-api.csv) относятся к коммиту `a0b5c0e9`. Здесь учитываем, какие операции можно выполнить через Odoo после каждого изменения. Считаем пары спецификация и operationId. Наличие операции в коде не гарантирует доступность в каждом регионе, поддержку всех параметров и успешную проверку в сети оператора.

## Сводка для ревью · 19.0.2.26.0

В тестах Odoo подтверждены **134 из 294 основных операций**. Это 65 из 191 для Voice и 69 из 103 для Messaging. В исходном коде были найдены 32 и 8 соответственно. Все 40 прежних вызовов воспроизводятся. Из 54 операций, появившихся при сравнении схем 2024 и 2026 годов, тесты покрыли 16 из Messaging. Изменение схемы само по себе не датирует запуск функции.

| Этап | До изменений | Ответ SDK 2xx | В реестре | Без подтверждения |
|---|---:|---:|---:|---:|
| V1 · Вызовы и приложения | 8 | 17 | 17 | 0 |
| V2 · Очереди и конференции | 0 | 20 | 20 | 0 |
| M1 · Сообщения и медиа | 1 | 9 | 9 | 0 |
| M2 · Сервисы, отправители и домены | 0 | 40 | 40 | 0 |
| M3 · WhatsApp, RCS и Content | 7 | 20 | 20 | 0 |
| V3 · Записи, транскрипции и Insights | 4 | 4 | 65 | 61 |
| N · SIP и номера в основном контуре | 20 | 24 | 81 | 57 |
| M4 · Согласия и защита | 0 | 0 | 34 | 34 |
| R · Потоковое аудио | 0 | 0 | 6 | 6 |
| P · Платежи | 0 | 0 | 2 | 2 |
| **Voice и Messaging** | **40** | **134** | **294** | **160** |
| Смежные продукты | 8 | 18 | 493 | 475 |
| Дополнение Bulk Messaging | 0 | 0 | 20 | 20 |

[Реестр доказательств](2026-12-22-twilio-evidence.csv) фиксирует пары спецификация + operationId, выполненные методы, тесты, переданные поля, HTTP-коды и SDK. В разных версиях схем встречаются одинаковые operationId. Сравнение по одному имени теряет операции. Успехом считаем ответ 2xx тестового HTTP-обработчика при вызове из рабочего кода через Twilio Python SDK 9.14.1. Такой ответ может подтверждать только приём запроса. Для доставки, записи разговора или регистрации нужны отдельные последующие события. **Сетевые испытания в эту метрику не входят.**

### Глубина и доступность

- В 45 из 134 проверенных основных операций схема задаёт поля тела. Зафиксировано 180 из 323 пар «операция и поле тела» и 46 из 159 параметров строки запроса, включая пагинацию. Учитываются имена верхнего уровня по всем успешным сценариям. Одновременная передача всех полей часто невозможна. Отдельно проверять сочетания, вложенные типы, ответ и бизнес-результат.
- [CreateCall](https://www.twilio.com/docs/voice/api/call-resource) использует 12 из 39 полей с учётом очередей и конференций, обычная ветка вызова передаёт меньше. AMD через TwiML и Participants не засчитывается в параметры CreateCall. [CreateMessage](https://www.twilio.com/docs/messaging/api/message-resource) использует 17 из 26 полей, [CreateParticipant](https://www.twilio.com/docs/voice/api/conference-participant-resource) — 17 из 60.
- В [карте справочника](2026-12-22-twilio-resources.csv) 250 операций сопоставлены с HTTP-маршрутом или примером в документации. У 44 есть только обзор семейства и точный контракт из OpenAPI. В 82 строках есть объявление GA для продукта или сценария, в 31 отмечена Public Beta по документации или анонсу, в шести указан вариант Client с Private Beta, в одной Pilot, в восьми устаревшие ресурсы. Для 166 статус нужно уточнять. Нельзя приравнивать анонс GA продукта к доступу ко всем его операциям или считать долю GA от 294. Два старых вызова Notifications учтены в V1, отключены по умолчанию и отделены от Monitor Alerts.
- Проверить [регион](https://www.twilio.com/docs/global-infrastructure/regional-product-and-feature-availability) и [доступность функций SMS в IE1](https://www.twilio.com/docs/global-infrastructure/messaging-eu-feature-availability). [Настройка сервиса](https://www.twilio.com/docs/messaging/api/service-resource) остаётся Public Beta, отправка через готовый сервис имеет статус GA. Для [Client Configurations](https://www.twilio.com/docs/voice/api/clientconfiguration-resource) нужен отдельный допуск.
- Приоритет для V3 — сверка записей и доступ к аудио. [Автоматическая транскрипция](https://www.twilio.com/docs/configurations/batch-transcriptions) ограничена для внешнего хранилища и шифрования. [Отдельное задание](https://www.twilio.com/docs/voice/api/batch-transcription-resource) с mediaUrl требует проверки прав на передачу аудио и срока ссылки. Перед массовыми отправками нужны M4 и проверка отмены уже запланированных сообщений при отзыве согласия.

**Отдельно от 807 строк.** Не прибавляем к исходному знаменателю загрузку бинарных [медиа сообщений](https://www.twilio.com/docs/messaging/api/media-resource) и [аудио записей](https://www.twilio.com/docs/voice/api/recording), наблюдения Monitor, TwiML, вебхуки и браузерный SDK. Для следующего снимка также проверить списки [Recording](https://www.twilio.com/docs/configurations/recording-configuration-resource), [Transcription](https://www.twilio.com/docs/configurations/transcription-configuration-resource) и Client, сброс Client Default и [шесть методов Redaction Configurations](https://www.twilio.com/docs/configurations/redaction/redaction-configuration-resource). В выбранных схемах нет для них отдельных operationId.

### Воспроизводимая проверка

Запуск из корня репозитория. Первая команда работает на стандартной библиотеке Python без Odoo. Для экспорта нужны оригинальные JSON-файлы [снимка Twilio 2.12.1](https://github.com/twilio/twilio-oai/tree/a3e114330c3a24cf88118553ce9d4c69b7c0b67c/spec/json) в каталоге `OAI`.

```sh
python3 tools/check_twilio_coverage.py
python3 tools/check_twilio_coverage.py --openapi-dir "$OAI" --export /tmp/twilio-coverage.csv
```

Для динамической сверки использовать отдельную базу Odoo 19 с установленными `connect_twilio` и `connect_twilio_crm`, путём к модулям и тестовыми данными. Полный журнал остаётся локальным. Обёртка блокирует внешние HTTP-запросы через requests к Twilio и добавляет только имена методов, тестов, полей, коды ответа и версию SDK. В реестре нет адресов запросов, заголовков, идентификаторов клиентов и значений полей.

```sh
python3 tools/trace_twilio_tests.py -d "$TEST_DB" --without-demo -u connect_twilio,connect_twilio_crm \
  --test-tags /connect_twilio,/connect_twilio_crm --stop-after-init >/tmp/twilio-tests.log 2>&1
python3 tools/check_twilio_coverage.py --openapi-dir "$OAI" --trace-log /tmp/twilio-tests.log
```

Проверяются контрольные суммы исходного CSV и 30 файлов схем, 787 методов, хостов и путей, наличие символов Python, успешные HTTP-коды, имена полей и отсутствие пропавших операций. Для 20 строк Bulk Messaging источником служат ссылки на продуктовый справочник. Когда тесты изменены намеренно, добавить `--update` к последней команде и проверить разницу в реестре. Неполный прогон не должен заменять принятый снимок.

### Порядок ревью и приёмка

Сначала смотреть изменения в основании цепочки. Каждый черновик сравнивается с предыдущим, до объединения проверять всю цепочку на соответствующей версии Odoo.

| Область | Черновики в порядке зависимостей |
|---|---|
| Журнал, WhatsApp, перенос EE и исходящие звонки | [#280](https://github.com/oduist/connect_addons_ng/pull/280), [#283](https://github.com/oduist/connect_addons_ng/pull/283), [#284](https://github.com/oduist/connect_addons_ng/pull/284) |
| Очереди, конференции и файлы | [#285](https://github.com/oduist/connect_addons_ng/pull/285), [#286](https://github.com/oduist/connect_addons_ng/pull/286), [#287](https://github.com/oduist/connect_addons_ng/pull/287) |
| Адреса WhatsApp, синхронизация, гонки событий и тесты SDK | [#291](https://github.com/oduist/connect_addons_ng/pull/291), [#292](https://github.com/oduist/connect_addons_ng/pull/292), [#293](https://github.com/oduist/connect_addons_ng/pull/293), [#294](https://github.com/oduist/connect_addons_ng/pull/294), [#295](https://github.com/oduist/connect_addons_ng/pull/295) |
| M2 · Сервисы, пул и ссылки | [#296](https://github.com/oduist/connect_addons_ng/pull/296), [#297](https://github.com/oduist/connect_addons_ng/pull/297) |
| M3 · Шаблоны, регистрации и RCS | [#298](https://github.com/oduist/connect_addons_ng/pull/298), [#299](https://github.com/oduist/connect_addons_ng/pull/299), [#300](https://github.com/oduist/connect_addons_ng/pull/300) |
| S3 · Контролируемая смена учётных данных | [#301](https://github.com/oduist/connect_addons_ng/pull/301) |
| Реестр покрытия и его проверка | [#302](https://github.com/oduist/connect_addons_ng/pull/302) |
| Регионы SMS и ответы из обсуждений | [#303](https://github.com/oduist/connect_addons_ng/pull/303), [#304](https://github.com/oduist/connect_addons_ng/pull/304) |
| Проверка каналов и отложенные файлы | [#305](https://github.com/oduist/connect_addons_ng/pull/305) |

Для SMS в IE1 проверяем адреса двух региональных API, ключи, три типа отправителей и запрет отправок с номерами +1. Для AU1 обращения к Messaging закрыты. Смена региона сохраняет доступ к разрешённым локальным файлам и обработку статусов по исходному SID. Повторная отправка через другой регион заблокирована.

На Odoo 19 проверены заполненная база и отдельная установка, в том числе совместная работа с CRM, Asterisk, Book, Telnyx и ElevenLabs в разных наборах. На отдельном стенде Odoo 18 проверены те же исходники Python без публикации бэкпорта. Обновление с 19.0.2.5.4 прошло без запроса в Twilio, сохранены приложение, номер, домен, маршрут CRM, история и старая привязка S3. В тестах с раздельными транзакциями проверены доставка до фиксации отправки, повтор SQL-транзакции, одновременные ответы и выход клиента во время дозвона.

До запуска в рабочем аккаунте нужны согласованные тестовые адресаты и лимит, внешний HTTPS, проверка линии через SIP и браузер, слышимости при консультации, реальной доставки SMS/MMS, WhatsApp и RCS с резервной доставкой, доступа к файлам и тарифов. Для S3 нужен отдельный тест записи после выбора нового SID в Console. На стенде применялись искусственные данные и имитация ответов оператора.

## V1 · Calls и TwiML Applications · 19.0.2.7.0–2.8.0

В рабочем коде есть обращения для 17 из 17 operationId раздела V1. Устаревшие Notifications выделены отдельно. Пути указаны относительно `connect_twilio/`.

| Операции из реестра | Где использовать | Где проверять |
|---|---|---|
| ListApplication, FetchApplication | Настройки → TwiML Apps, поиск, привязка и сравнение | `models/twiml.py`, `tests/test_twiml_apps.py` |
| CreateApplication, UpdateApplication, DeleteApplication | Публикация, смена региона, проверка ссылок перед удалением | `models/twiml.py`, `tests/test_twiml_apps.py` |
| CreateCall | Исходящий звонок, определение автоответчика на стороне клиента | `models/settings.py`, `tests/test_voice_routing.py` |
| ListCall, FetchCall, UpdateCall | Поиск дочерних линий, сверка по SID, отмена и завершение, перевод | `models/voice.py`, `models/channel.py`, `tests/test_voice_control.py`, `tests/test_forward_call.py` |
| ListCallEvent | События завершённой линии с задержкой до появления данных в Twilio | `models/voice_history.py`, `tests/test_voice_tools.py` |
| ListCallNotification, FetchCallNotification | Устаревший источник, выключен по умолчанию. Также доступен Monitor Alert по SID | `models/voice_history.py`, `tests/test_voice_tools.py` |
| CreateUserDefinedMessageSubscription, CreateUserDefinedMessage, DeleteUserDefinedMessageSubscription | Подписка на активную линию, служебная подсказка и подтверждение из браузера | `models/voice_messages.py`, `tests/test_voice_tools.py`, `tests/test_webhook_signature.py`, `tests/test_voice_notes.mjs` |
| DeleteCall, DeleteArchivedCall | Удаление журнала Twilio или архивной копии. Только администратор при явном включении | `models/voice_history.py`, `tests/test_voice_tools.py` |

Проверка V1 включает тесты Odoo 19, подписанные HTTP-запросы к локальной Odoo, имитацию ответов REST, тесты обработчиков браузерного телефона и просмотр форм на тестовых данных. Для сетевой приёмки нужны отдельное приложение, внешний HTTPS, две зарегистрированные линии и согласованный тестовый вызов. Для удаления использовать только одноразовые данные. Проверить создание приложения без переключения рабочих номеров, ответы и повторы, сверку после пропущенного события, приватность подсказки, сохранность локальной истории и восстановление прежних настроек.

Решения и ограничения описаны в [ADR-106](../decisions/106-twilio-voice-control.md) и [ADR-107](../decisions/107-twilio-applications-and-voice-events.md).

## V2 · Очереди · 19.0.2.9.0

В рабочем коде есть обращения для 8 операций очередей. Ещё 12 операций V2 относятся к конференциям, участникам и записям конференций.

| Операции из реестра | Где использовать | Где проверять |
|---|---|---|
| ListQueue, FetchQueue | Настройки → Call queues и привязка очереди по SID и имени | `models/queue_api.py`, `tests/test_queue_api.py` |
| CreateQueue, UpdateQueue, DeleteQueue | Вкладка Twilio в очереди. Изменения в аккаунте выключены по умолчанию | `models/queue_api.py`, `tests/test_queue_api.py` |
| ListMember, FetchMember, UpdateMember | Проверка ожидающих, выбор точного участника, выход в приложение TwiML | `models/queue.py`, `models/queue_api.py`, `tests/test_queue.py`, `tests/test_queue_api.py` |

Сценарии для сети Twilio — два абонента в очереди, запоздалый ответ оператора, выход по клавише, тайм-аут, переполнение и перенаправление одного из ожидающих. В тестах используются локальные подписанные запросы и имитация HTTP-ответов. См. [ADR-105](../decisions/105-twilio-enqueue.md).

## V2 · Конференции · 19.0.2.10.0

В коде добавлены обращения для оставшихся 12 операций V2. Маршрут конференции включается отдельно. При переводе у клиента остаётся одна карточка звонка.

| Операции из реестра | Где использовать | Где проверять |
|---|---|---|
| ListConference, FetchConference, UpdateConference | Сверка комнаты по имени и SID, завершение | `models/conference_controls.py`, `tests/test_conference.py` |
| ListParticipant, FetchParticipant, CreateParticipant, UpdateParticipant, DeleteParticipant | Оператор, удержание, микрофон, консультация, перевод и супервизор | `models/conference.py`, `models/conference_controls.py`, `tests/test_conference.py` |
| ListConferenceRecording, FetchConferenceRecording, UpdateConferenceRecording, DeleteConferenceRecording | Поиск, пауза, продолжение и удаление записи с сохранением локальной истории | `models/conference_recording.py`, `tests/test_conference.py` |

Для сетевой приёмки нужны тестовый номер, клиент, два оператора и супервизор. Подтвердить изоляцию звука при удержании и подсказке, возврат после занятости, перевод, длительность и запись на стороне Twilio и S3. Видео не входит в объём. См. [ADR-108](../decisions/108-twilio-conferences.md).

## M1 · Сообщения и вложения · 19.0.2.11.0

В коде есть обращения для 9 операций M1. Расписание использует уже созданный Messaging Service. Управление его пулом отправителей относится к M2.

| Операции из реестра | Где использовать | Где проверять |
|---|---|---|
| CreateMessage, FetchMessage, ListMessage | Отправка, проверка статуса, поиск и восстановление входящего по SID | `models/message_delivery.py`, `models/message_api.py`, `tests/test_message_media.py` |
| UpdateMessage, DeleteMessage, CreateMessageFeedback | Отмена, очистка текста и удаление в Twilio, подтверждение действия клиента | `models/message_api.py`, `tests/test_message_media.py` |
| ListMedia, FetchMedia, DeleteMedia | Список, фоновая загрузка, проверка прав, удаление отдельной копии в Twilio | `models/message_media.py`, `controllers/message_media.py`, `tests/test_message_media.py` |

Для сетевой приёмки нужны публичный HTTPS, тестовый Messaging Service, номер с MMS и согласованные адресаты. Проверить два вложения, время и отмену, доступ к карточке CRM, восстановление и обратный порядок событий. [ADR-109](../decisions/109-twilio-message-media.md).

## M3 · WhatsApp, первая часть · 19.0.2.12.0

Входящие сообщения с номером, BSUID и Parent BSUID сохраняют документ при однозначной связи по проверенному событию. В карточке доступны запрос контакта, запрос разрешения и звонок с исходного бизнес-номера. Для браузера есть отдельный маршрут, выключенный по умолчанию. Оба способа набора проверяют разрешение для точной пары номеров. Проверки находятся в `tests/test_whatsapp_identity.py`, `tests/test_webhook_signature.py` и `tests/test_whatsapp_originate.py`.

Эта часть M3 использует существующие Messages и Content. Она не прибавляет новых operationId. Проверка в сети требует доступного WhatsApp Business Calling, зарегистрированного отправителя, разрешённой страны, браузера и клиента с возможностью скрывать номер. Регистрация отправителя, остальные типы Content и RCS остаются в следующей части M3. См. [ADR-104](../decisions/104-twilio-message-events.md).

## Этап 0 · Обмен с аккаунтом и подпись · 19.0.2.13.0

В настройках разнесены проверка доступности API, импорт в Odoo и публикация одного маршрута. Импорт повторно читает все страницы и сверяет изменения с предпросмотром. Ошибка на любой странице останавливает операцию. Номера, Caller ID, WhatsApp и шаблоны Content остаются в Odoo, даже если Twilio перестал возвращать их. Для SIP-доменов и сотрудников разделены привязка, создание и удаление. Для проверенных вебхуков обязательны текущий аккаунт и подпись. Есть режим смены ключей без отключения проверки.

Проверки в `tests/test_catalog.py` и `tests/test_webhook_signature.py` используют SDK, локальные HTTP-запросы и моделирование ответов Twilio. Для сетевой приёмки нужны выделенный домен, тестовый номер и сохранённая конфигурация маршрутов. На этапе проверки доступа достаточно чтения. Любая публикация, верификация номера, смена пароля или удаление требуют отдельного действия. См. [ADR-110](../decisions/110-twilio-account-sync.md).

## V2 · Выход во время дозвона · 19.0.2.14.0

В очереди вызов оператору и выход клиента могут завершиться в любом порядке.
Повторная сверка после обеих транзакций позволяет отменить поздно обнаруженный
вызов, сохранить разговор с ответившим сотрудником и избежать повторного
платного запроса. В `tests/test_queue.py` проверяются поздний SID, ранний
вебхук, тайм-аут, конфликт идентификаторов и отсутствие финального события.
См. [ADR-105](../decisions/105-twilio-enqueue.md).

## V1 и M1 · Повтор транзакции и смена аккаунта · 19.0.2.15.0

Odoo может повторно вызвать отправку после конфликта записи в PostgreSQL.
Для синхронных CreateCall и CreateMessage сохраняется подтверждённый
результат в рамках одного запроса. Для потерянного ответа по сообщению
сохраняется карточка с предупреждением. Одно ручное повторение по карточке
сохраняет отслеживание действий клиента. После неудачной отправки по
расписанию сотрудник сам выбирает новое время. У старых карточек после смены
аккаунта остаются локальные файлы с проверкой прав. Проверки находятся
в `tests/test_paid_request.py`, `tests/test_message_media.py`,
`tests/test_voice_routing.py`, `tests/test_voice_control.py` и `tests/test_whatsapp_identity.py`.

## Этап 0 и V1 · Проверка HTTP-запросов SDK · 19.0.2.16.0

В тестах для TwiML, записи, перевода, дозвона из очереди, шаблонов
WhatsApp и проверки доступа используются локальные ответы на HTTP-запросы
настоящего SDK. При переводе проверяются аккаунт и единственная активная
линия, а при остановке записи дополнительно проверяется её идентификатор.
Отображается сумма в валюте текущего аккаунта. При смене региона или
аккаунта старый баланс очищается. См. [ADR-064](../decisions/064-twilio-blind-transfer.md)
и [ADR-106](../decisions/106-twilio-voice-control.md).

## M2 · Сервисы и пул отправителей · 19.0.2.17.0

В настройках доступен поиск сервисов и коротких кодов. Существующий
сервис подключается по MG SID. Сервис, номер, короткий код, именованный
отправитель, его вариант для страны и канал проверяются в рамках одного
аккаунта. Изменения в Twilio требуют повторной сверки. Оператору обе
модели закрыты. См. [ADR-111](../decisions/111-twilio-messaging-services.md)
и `tests/test_messaging_service.py`.

Для SMS/MMS и WhatsApp можно назначить разные сервисы по компаниям.
Фактический отправитель берётся из ответа API, подписанного события
или ручной сверки. Планирование и отмена доступны и при автоматическом
выборе номера. Проверки в `tests/test_service_delivery.py`.

## M2 · Короткие ссылки · 19.0.2.18.0

В сервисе появились проверка домена, DNS и TLS, настройка резервного
адреса, привязка домена, управление сертификатами и обработка подписанных
событий. Сокращение включается отдельно для каждого сообщения с URL.
Просмотр и переход отображаются в карточке раздельно. Тесты в
`tests/test_link_domain.py` и `tests/test_webhook_signature.py`.
Для сетевой приёмки нужны выделенный домен, DNS, активная функция
Link Shortening и проверка формата подписи на этом аккаунте.

## M3 · Content · 19.0.2.19.0

В коде есть обращения для 12 операций Content. Для одинаковых имён
в v1 и v2 учитываем и спецификацию, и operationId.

| Операции | Сценарий | Проверки |
|---|---|---|
| v1 ListContent, ListContentAndApprovals, ListLegacyContent | Инвентаризация, импорт, сопоставление прежних имён | `test_catalog.py`, `test_content.py` |
| v2 ListContent, ListContentAndApprovals | Поиск по имени, языку и типу с согласованием или без | `test_content.py` |
| v1 FetchContent, CreateContent, UpdateContent, DeleteContent | Публикация, замена без смены SID до подачи на согласование, удаление | `test_content.py`, `test_catalog.py` |
| v1 CreateApprovalCreate, FetchApprovalFetch, UpdateApprovalCreate | Заявка, статус и отдельное изменение ставки Max Pricing | `test_catalog.py`, `test_content.py` |

Для 15 типов из схемы есть положительная и отрицательная пробы структуры.
Доступность каждого типа, доставка и списания требуют отдельной сетевой
приёмки. Ставки по умолчанию выключены. Подробнее в
[ADR-112](../decisions/112-twilio-content.md).

## M3 · WhatsApp Senders · 19.0.2.20.0

| Операции | Сценарий | Проверки |
|---|---|---|
| messaging_v2 ListChannelsSender, FetchChannelsSender | Импорт и сверка по SID, номеру и WABA | `test_catalog.py`, `test_sender_admin.py` |
| messaging_v2 CreateChannelsSender, UpdateChannelsSender, DeleteChannelsSender | Дополнительный номер, проверка кода, профиль, имя и удаление созданного здесь отправителя | `test_sender_admin.py` |
| messaging_v2 CreateTypingIndicator, messaging_v3 CreateV3TypingIndicator | Явное действие оператора на проверенном входящем сообщении | `test_sender_admin.py` |
| messaging_v3 FetchV3WhatsappMessageCostEstimate | Оценка по стране и периоду без установки ставки | `test_sender_admin.py` |

Первый номер и регистрацию бизнеса проводит владелец через Twilio.
Доступ к Max Pricing и версия индикатора зависят от аккаунта.
См. [ADR-113](../decisions/113-twilio-senders.md).

## M3 · RCS и резервная доставка · 19.0.2.21.0

В M3 проверяются 20 операций. RCS использует существующие CreateMessage,
FetchMessage, FetchContent, пул отправителей и CreateV3TypingIndicator.
Не считаем их повторно. В `tests/test_rcs.py` проверяются явный выбор
оператора, карточка с переменными и альтернативным текстом, одна отправка
с автоматическим выбором транспорта в Twilio, привязка полученной кнопки
к документу и защита от устаревших событий. Для сетевой приёмки нужны
активный агент, разрешённый резервный отправитель, два тестовых адресата
с RCS и без него и сверка статусов, фактического канала и тарифа в Twilio.
См. [ADR-114](../decisions/114-twilio-rcs.md).

## Смежные операции · AWS Credentials · 19.0.2.22.0

Вместо удаления всех совпадений по имени администратор готовит вторую учётную запись, проверяет запись разговора в S3 и подтверждает удаление по старому SID. Управление выключено по умолчанию. Выбор в Twilio Console и отзыв самого ключа в AWS остаются ручными. Вызовы Accounts v1 покрывают List, Fetch, Create, Update и Delete для CredentialAws. Тесты SDK проверяют отказ при создании, неоднозначное имя на следующей странице, смену аккаунта и восстановление после потери ответа. См. [ADR-060](../decisions/060-s3-recording-storage.md).

## M2 и N · Регион обработки SMS · 19.0.2.24.0

В [Routes V3](https://www.twilio.com/docs/global-infrastructure/inbound-processing-api)
для номера и короткого кода доступны чтение и изменение региона SMS.
Вебхук назначения готовится отдельным действием. Перед переносом проверяются
аккаунт, отправитель, пулы в US1 и IE1, журнал незавершённых отправок и URL.
В запрос изменения региона передаётся только `messagingRegion`.
Эти четыре операции относятся к смежной группе Numbers.

## M2 и M3 · Изменение пула после синхронизации · 19.0.2.25.0

В US1 автоматический выбор отправителя SMS и MMS учитывает каналы,
добавленные в Twilio после синхронизации. Перед отправкой, ручным повтором
и постановкой в расписание читаем все страницы списка каналов. При
добавлении RCS или ошибке чтения сообщение не уходит. Для вложений
различаем остановку до отправки и потерю ответа на запрос. Для запланированных
отправок важно сохранять отдельный SMS-сервис до доставки.

## M1 и M2 · Параметры доставки и стоимость · 19.0.2.26.0

В US1 можно задать срок ожидания в очереди и Smart Encoding для одного
SMS. Отдельно включается отправка текста как MMS через проверенный сервис.
В журнале сохраняются параметры, номер попытки, время и число сегментов.
Администратор видит сумму и валюту из ответа Twilio. Отсутствие цены
отличается от подтверждённого нуля. См. [ADR-111](../decisions/111-twilio-messaging-services.md).
