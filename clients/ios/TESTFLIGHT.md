# «Транстехком KPI» для iPhone

## Проверка на своём iPhone до подключения TestFlight

Подключите iPhone к Mac. В Xcode войдите под своим Apple Account, откройте `TranstehcomKPI.xcodeproj` и выберите свою **Personal Team** в **Signing & Capabilities**. Если предложенный Bundle Identifier уже занят, используйте уникальный идентификатор для личной проверки. В списке устройств выберите свой iPhone, при запросе включите на нём режим разработчика и нажмите **Run ▶**. При бесплатной подписи профиль действует семь дней, затем приложение можно снова собрать и установить через Xcode. [Условия Apple для Personal Team](https://developer.apple.com/support/compare-memberships/)

## Первая загрузка в TestFlight

Для распространения через TestFlight компании нужны активное членство в Apple Developer Program и доступ к App Store Connect. [Регистрация организации](https://developer.apple.com/programs/enroll/)

1. На Mac откройте `TranstehcomKPI.xcodeproj` в версии Xcode, которую принимает App Store Connect. В Xcode выберите схему `TranstehcomKPI`.
2. В настройках target откройте **Signing & Capabilities** и выберите команду компании в **Team**. Проверьте, что **Bundle Identifier** совпадает с идентификатором приложения в вашей команде Apple Developer. В проекте предложен `ru.transtehcom.kpi.ios`.
3. В App Store Connect создайте карточку iOS-приложения с тем же Bundle ID или откройте существующую. Для следующей загрузки той же версии увеличьте номер **Build** в Xcode.
4. Выберите устройство сборки **Any iOS Device**, затем **Product → Archive**. В Organizer выберите **Distribute App → App Store Connect** и загрузите сборку.
5. Когда Apple обработает сборку, откройте в App Store Connect вкладку **TestFlight**. Для директора и сотрудников создайте группу внешнего тестирования. Добавьте сборку, заполните информацию для проверки и, если экран входа требует авторизации, предоставьте Apple демонстрационный доступ через закрытую форму проверки.
6. После одобрения первой внешней сборки пригласите сотрудников по электронной почте. На iPhone сотрудник открывает приглашение в приложении TestFlight, нажимает **Установить** и входит в дашборд со своей рабочей учётной записью. Тестовая сборка доступна до 90 дней.

[Загрузка сборок в App Store Connect](https://developer.apple.com/help/app-store-connect/manage-builds/upload-builds/) · [Тестирование через TestFlight](https://developer.apple.com/help/app-store-connect/test-a-beta-version/testflight-overview/)
