# Реализация плана Twilio

[Исходный аудит](2026-12-22-twilio-api.md) и [реестр](2026-12-22-twilio-api.csv) относятся к коммиту `a0b5c0e9`. Здесь учитываем, какие операции можно выполнить через Odoo после каждого изменения. Считаем разные operationId отдельно. Наличие операции в коде не гарантирует доступность в каждом регионе, поддержку всех параметров и успешную проверку в сети оператора.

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
