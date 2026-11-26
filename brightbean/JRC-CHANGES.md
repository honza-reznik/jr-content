# Úpravy JR Content

## 2026-11-25 — P2-B30 (oprávnění ownera a admina organizace, schválení za klienta, název 2FA)

- **Jedno pravidlo přístupu do workspace** `apps/members/access.py`: `effective_workspace_membership(user, workspace)`
  vrací skutečné `WorkspaceMembership`, nebo pro **ownera a admina organizace** `OrgAccessMembership` (proxy model, jen
  v paměti, role owner, `save()`/`delete()` vyhodí `TypeError`) i bez řádku členství a i když mají řádek s nižší rolí
  (ten je v `real_membership`). Běžný člen organizace bez členství nic (404), cizí organizace nikdy, smazaná organizace nikdy.
  Přepojeno: `RBACMiddleware`, `member_workspaces`, `default_workspace_membership` (web i OAuth/MCP), nástěnka, detail,
  kalendář, komentáře, texty, náhledy, kanály, video (FreeFrame synchronizace včetně ownerů/adminů, kontrola přístupu,
  nahrávání), soukromé soubory, API klíče (vydání, úprava, ověření při každém požadavku, oprávnění), admin přehled.
  Zrušeno pravidlo P2-B13 „admin bez členství vidí v přehledu jen to, co klient“. Seznamy členů, pozvánky a příjemci
  upozornění dál čtou jen skutečná členství; stránka Members u ownera/admina píše „Full access to every workspace…“.
- Změna role v organizaci (`OrgMembership`) zařadí synchronizaci FreeFrame všech workspace organizace; migrace
  `jrc_video.0010` ji po nasazení zařadí pro všechny workspace s video projektem (worker `--pending`).
- **Schválení za klienta** (P-024): `can_decide_at_step(..., approving=True)` pustí ownera/admina organizace na krok
  `pending_client` dvoustupňového režimu, jen ke schválení (ne žádost o změny ani zamítnutí). `ApprovalAction.on_behalf_of_client`
  (migrace `approvals.0007`), historie „Approved by <jméno> on behalf of the client“, upozornění týmu jako po schválení klientem.
  Platí v detailu, na nástěnce (i hromadně), v REST (`_KeyMembership.is_org_access`) a MCP.
- **2FA**: odkaz `otpauth://totp/JR%20Content%3A%20<jméno nebo e-mail>?secret=…&issuer=JR%20Content&image=<https logo>`;
  `image` jen když `JRC_PUBLIC_ORIGIN` je HTTPS (`static/img/jrc-logo-256.png`, PNG z `jrc-logo.svg`). Stávající tajemství beze změny.
- Testy: `members/tests/test_org_full_access.py`, `accounts/tests/test_two_factor.py` (URI), upravené testy dřívějšího pravidla.

## 2026-11-15 — P2-FABLE (celková kontrola kódu)

- Deaktivovaný účet (`User.is_active=False`) ztrácí přístup i přes REST/MCP: klíč `bb_studio_…`, který vydal,
  přestane platit (`api_keys.services._issuer_still_authorized`), a jeho OAuth token pro MCP je odmítnut
  (`api.auth._resolve_oauth_actor`). Dosud oba fungovaly dál, dokud mu někdo neodebral členství; web i FreeFrame
  takový účet odmítaly už dřív.
- Detail obsahu: uložení popisku s `platform_post`, který není UUID ani `new:<kanál>`, odpoví 404 místo chyby 500.
- `approvals.views.version_diff`: nečíselné `v1`/`v2` odpoví 400 místo chyby 500.
- Náhledy kanálů: trvalé smazání obsahu (vyprázdnění koše) smaže po potvrzení transakce i soubory náhledů
  z bucketu `jrc-app` (`jrc_thumbnails.signals`), stejně jako přepisy videa.
- `RBACMiddleware`: nečlen dostane na každé adrese JR s workspace (všechny jmenné prostory `jrc_*`) 404, ne 403;
  dosud video a kanály odpovídaly 403 a potvrzovaly tak existenci cizího klienta. Upstream stránky nechávají 403.
  Test `members/tests/test_jrc_stranger_404.py` projde všechny registrované cesty `jrc_*` s `workspace_id`.

## 2026-11-14 — P2-B12

- Kanály mají vlastní HEX barvu, výchozí podle platformy, u ostatních stabilně z palety. Sdílený výpočet s workspace volí černý/bílý text s kontrastem nejméně 4,5:1. Barvy se zobrazují v menu, na nástěnce, ve štítcích detailu, v Publish (včetně mobilního kalendáře a legendy) i v přehledu.
- V nastavení kanálu je stejný color picker jako u workspace; nové zápisy procházejí centrální bránou oprávnění i kontrolou owner/manager + manage_social_accounts.
- Custom kanál má samostatnou faviconu z odkazu na profil; vlastní nahraná ikona má přednost. Změna odkazu smaže starou faviconu a zařadí jeden pokus na pozadí, ruční obnova je v nastavení. Zobrazení favicony používá stejnou kontrolu členství jako nahrané ikony.
- Faviconu stahuje omezená služba jrc-favicon-relay (stávající obraz jrc-smtp-relay s vlastním vstupním příkazem, 128 MiB, bez tajemství, pouze dva read-only soubory), aplikace i worker zůstávají jen v interní síti. Hlídá veřejné IP včetně všech DNS odpovědí, připojuje se přímo na prověřenou adresu, kontroluje přesměrování, TLS ověřuje hostname. Jen HTTP(S) na portech 80/443; HTML do 256 KiB, obrázek do 1 MiB, socket 2 s, celý oddělený proces včetně DNS nejvýš 8 s. Před uložením se raster ověří a znovu zapíše jako PNG do 128 × 128 (vstup nejvýš 4 miliony pixelů); SVG nepřijímáme.

## 2026-11-14 — P2-B09

- Nástěnka: přetažení myší a dotykovým úchytem, menu pravým tlačítkem / podržením / tlačítkem,
  výběr včetně Shift a dávkové přesuny, schválení (i klientem) a přesun do koše. Každý obsah se
  ověřuje samostatně stejnými pravidly `move_content`; schválení nepřeskakuje klientský krok.
- Koš (`Post.trashed_at`, migrace `composer.0024`): celé obsahy smazané z detailu a kalendáře
  se uchovají se všemi verzemi. Výchozí správci dotazů Post/PlatformPost je skryjí i z REST/MCP
  a publikace; obnova neobnovuje zrušené plány. Odebrání samotného kanálu dál chrání uloženou práci.
- Trvalé vymazání jen explicitně z koše: vzdálené video se odstraní po potvrzení databázové
  transakce. `VideoDeletionRequest` (`jrc_production.0008`) uchová nevyřízené odstranění pro
  opakování přes `jrc_sync_freeframe --pending`. FreeFrame uplatní vlastní lhůtu úklidu smazaných
  souborů; jeho obnova samotného videa neobnoví odstraněný JRC obsah. Databázové a S3 zálohy uchovávají také koš.
- Rychlý filtr názvů v prohlížeči, rozšířené hledání v textech, shotlistu, popiscích, Discussion
  a video komentářích přes FreeFrame API pod identitou uživatele. Soukromé rozepsané texty se
  hledají jen jejich vlastníkovi s aktuálním právem upravovat; klient nevidí interní komentáře.

## 2026-11-14 — P2-B18

- Stažení verze i finálního videa po kontrole oprávnění streamuje přes servisní účet FreeFrame. Každý nový požadavek včetně rozsahu bajtů znovu prochází pravidlem JRC; prohlížeč nedostává obecný odkaz na originál. Chybějící originál má dál vysvětlené potvrzení MP4, které vede zpět na stejný autorizovaný endpoint.
- Kapacita se počítá skutečnému uživateli společně s přehráváním. Přenos musí dosahovat průměru alespoň 64 KiB/s v každém samostatném 300s okně; 30s limit nečinnosti zůstává. Přenos 4 GiB při této rychlosti trvá přibližně 18,2 hodiny a smí pokračovat.
- Proxy: `/jrc/video-api/jrc-sync/*` vrací zvenku 404; Brightbean volá FreeFrame API interně (`http://jrc-ff-api:8000`), prohlížeč tyto cesty nepoužívá.
- Sdílené odkazy FreeFrame ve spravovaných projektech: stahování vždy vypnuté (403 při pokusu, nové i upravené odkazy `allow_download=false`).

## 2026-11-13 — P2-B03

- Starý editor (`composer.views.compose`, adresy `compose/` a `compose/<id>/`) se už nezobrazuje: po vlastních kontrolách
  přístupu (stejné odmítnutí jako dřív) přesměruje existující obsah na detail JR (`?tab=publish`, když odkaz nesl kanál
  nebo `publish_now`) a nový příspěvek na stránku New content (`jrc_production:new_content`) s datem a kanálem z kalendáře.
  Všechny odkazy šablon (kalendář, fronta, koncepty, schvalování, kalendář organizace, + New v menu) vedou rovnou na
  detail (z kalendáře a fronty na záložku Publish, ze schvalování na Approval) nebo na New content. Ostatní endpointy
  composeru (uložení, mazání, klon, šablony) zůstávají; jejich přesměrování na editor skončí na detailu.
- Delete obsahu se přesunul na detail JR (stejný endpoint `post_delete` a pravidlo `content_delete_blocker`).
- Jediná cesta vytvoření obsahu `jrc_production.services.create_content`: popis = verze 1 Conceptu
  (`jrc_texts.services.create_initial_concept`, prostý text bez Markdownu), volitelná výchozí fáze přesunem z Idea přes
  `move_content` (nabídka `initial_stages`), datum = návrh, u Ready plánované datum.
- + New v menu: Idea (okno New idea) a Content (prázdný detail). Hláška po vytvoření obsahu má odkaz na nový obsah.
- Nástěnka: datované karty podle data (nejbližší nahoře), pod nimi nedatované v pořadí vytvoření (nejnovější dole);
  Published beze změny. Detail má odkaz „Content board“ zpět na nástěnku s naposledy použitým filtrem.
## 2026-11-13 — P2-B01

- Testovací kopie mají v `BudgetedEmailBackend` kontrolu všech příjemců (To/Cc/Bcc) před rozpočty a SMTP.
  Povoleny jsou domény `.invalid` a přesné adresy z `JRC_TEST_EMAIL_ALLOW`; jiná adresa zastaví celou zprávu,
  logují se jen počty. Pouze projekt `jrc` zachovává původní chování.
- Obnova mimo `jrc` před spuštěním aplikací anonymizuje adresy BB i FF, odstraní uloženou poštu a čekající
  e-mailová doručení. `make sanitize-test` provede stejný krok nad existující kopií; ID a hesla zachovává.

## 2026-11-07 — P1-B34

- CSV import (`composer.views`): náhled používal neexistující `SocialAccount.Platform` (upstream volby přesunul do
  `PlatformCredential.Platform`) a vždy padal 500. Platformy se berou z volby pole `SocialAccount.platform`. Náhled
  i import používají jednu kontrolu řádku (`_csv_row_problems`, nově i čas `HH:MM`): import přeskočí přesně řádky,
  které náhled označil; každý řádek se ukládá ve vlastním savepointu (nevznikne příspěvek bez kanálů).
- Úprava schváleného obsahu (upstream „Option A“: uložení, autosave, přidání/odebrání média) ho vrátí do Review
  jen v režimech s povinným schválením (`permissions.edit_returns_to_review`); v „No approvals“ a „Optional
  approvals“ zůstane schválený. Text v composeru („saving changes sends it back for re-approval“) podle téhož.
- Kalendář: jedno pravidlo `calendar.drag.drop_refusal` pro přetahovatelný čip (filtr `can_drop`) i pro
  `reschedule_post`. Každé přetažení mění plánovaný čas, proto vždy vyžaduje `can_schedule` (dřív schválené
  a čekající kopie přesunul i editor); Draft jen tam, kde ho režim pustí ven.
- Test `jrc_ui/tests/test_model_references.py`: každý import (i uvnitř funkcí) a každé `Model.atribut` v kódu existuje.

## 2026-11-06 — P1-B27

- Režim schvalování se čte na jednom místě (`apps/members/permissions.py`): `can_decide_at_step` (kdo rozhoduje,
  P1-B25) a nově `release_blocker` / `approval_required` / `client_approval_required` (co musí proběhnout, než kopie
  obsahu „půjde ven“ – naplánování, zveřejnění včetně ručního označení, stažení finálního videa a náhledu).
  „No approvals“ a „Optional approvals“ pustí Draft přímo, povinné režimy až po schválení; schválená kopie jde
  naplánovat ve všech režimech (dřív ji REST/MCP v povinných režimech odmítaly).
- Stejné pravidlo používá detail JR (Publish: Set date, Mark as published, stažení, důvody zakázaných akcí),
  nástěnka (Ready z Draftu, pole data), REST/MCP fáze, služba `composer.services.require_release_allowed`
  (REST/MCP plánování), upstream composer (Schedule, Publish now, fronta, chip), kalendář (přetažení Draftu,
  hromadné Publish) a CSV import (datované řádky zůstanou v povinných režimech koncepty).
- Karta Schválení netvrdí „Approved and planned“ u obsahu naplánovaného bez povinného schválení.
- Test `test_approval_modes.py`: matice režim × role × akce a kontrola, že každé místo „odchodu“ obsahu je
  prověřené a používá sdílené pravidlo.

## 2026-11-06 — P1-B28

- Publish na telefonu zobrazuje měsíc a týden jako seznam všech dnů; zachovává filtry,
  všechny položky dne, svátky, události měsíce a odkazy pro plánování. Desktop ponechává mřížku.
- Sdílená šablona dovoluje stránce zvolit obsah v přirozené výšce. Publish tak posouvá
  hlavní oblast včetně čekajících položek a neuzavírá kalendář do zbytku výšky okna.
- Skryté vstupy náhledů, popisky a stavové texty detailu mají souřadnice uvnitř svého
  kontejneru; nahrání náhledu ani fokus formuláře neprodlužují vnější dokument.
- Výběr kanálu v Manage channels se vejde do kontejneru i s dlouhým názvem.
## 2026-11-05 — P1-B24

- E-maily účtu mají společnou značku JR Content; odkazy používají veřejný původ a předponu
  aplikace, nezávisle na historickém záznamu Site či vnitřním hostiteli požadavku. Reset pro
  neznámou adresu při registraci jen na pozvánku vysvětlí další postup bez nefunkčního odkazu.
- Pozvánka má sjednocený předmět i textovou část, upozornění také textovou patičku JR Content.
- Migrace `members.0004` ukládá příjemce přijetí (`accepted_by`): návrat po registraci na již
  přijatý odkaz přesměruje téhož uživatele s trvajícím členstvím do aplikace. Cizí návštěvník,
  odvolané členství a historické přijaté pozvánky bez známého příjemce zůstávají odmítnuté.

## 2026-11-04 — P1-B09

- Shotlist u obsahu: `ShotlistItem` (text, poznámka, hotovo, pořadí, kdo/kdy změnil) a historie
  `ShotlistChange` v `apps/jrc_production` (migrace 0003, datová 0004). Každý obsah má automatickou
  položku „Thumbnail photo“ (signál `post_save` u `composer.Post`), odškrtává se ručně a nejde smazat.
- Záložka Shotlist za Script, změny v History, „Shotlist x/y done“ na kartě nástěnky.
- REST `/api/v1/posts/{id}/shotlist` (GET, POST) a `/shotlist/{item_id}` (PATCH, DELETE); upstream
  `apps/api/api.py` jen registruje nový router.
- Opravy kontroly: zápis REST ověřuje povolené kanály pod zámkem obsahu a aktuální oprávnění člena,
  přesun ukládá autora a čas změny. Při ztracené odpovědi (včetně přerušeného čtení jejího těla)
  rozhraní načte aktuální seznam bez automatického opakování zápisu.
- Integrace s P1-B07/B08: ukazatel je ve sdílené kartě i u rychlého nápadu; Concept zůstává
  výchozí bez scénáře, pořadí záložek Concept, Script, Shotlist, Video, Caption, Approval,
  Comments, Publish, History. Historie zachovává také události videa z P1-B13.

## 2026-11-04 — P1-B13, oprava review 1

- Set date v Publish otevírá vlastní formulář pro jednu schválenou ruční kanálovou kopii,
  ukládá budoucí termín v pásmu klienta a zachovává ostatní kopie. Oprávnění odpovídá
  plánování na nástěnce; ruční kanály zůstávají vyloučené z automatického publikování.
- Formulář podporuje video z FreeFrame bez příloh PostMedia, hlásí neplatný čas
  včetně nejednoznačného času při změně letního času a vyžaduje ochranu CSRF.

## 2026-10-27 — P1-B06

- Obsah lze založit bez kanálu; zapnuté kanály klienta se připojují jen výslovnou volbou.
  Nástěnka a seznam nabízejí filtr No channel; bez termínu obsah zůstává mimo kalendář,
  s navrženým termínem se zobrazuje bez publikačního místa a přesouvání myší.
- Detail dovoluje přidávat/odebírat kanály při přípravě obsahu podle oprávnění autora.
  Popisek s historií ani video nelze odebráním kanálu smazat. Video, Caption a Publish
  bez kanálu odkazují na jeho přidání. Review a další fáze vyžadují kanál.
- REST POST /posts přijímá žádný kanál, social_account_id nebo social_account_ids.
  POST /posts/{id}/channels a DELETE /posts/{id}/channels/{platform_post_id}
  sdílejí pravidla detailu a kontrolují oprávnění i seznam kanálů API klíče.
  Obsah bez kanálu zůstává omezen na pracovní prostor klíče. OpenAPI popisuje nové vstupy a cesty.
- Ověření P1-B06 používá pouze existující obrazy, bez sestavení, stahování a nových balíčků.

## 2026-10-27 — P1-B03

- Oprava review: společná kontrola aktuálního přístupu běží před každým
  přenosem i na původních cestách knihovny a přehrávače v editoru. Archivovaný
  pracovní prostor a smazaná organizace se odmítají také u sdílené knihovny.
- Média, jejich verze a náhledy, avatary, ikony a přílohy komentářů vydává `/files/`
  až po kontrole aktuálního přihlášení a práv k přesnému objektu. Klient ani čtenář
  nemůže otevřít přílohu interního vlákna; zrušené členství přestává platit ihned.
- Stažení médií, příloh a finálního videa používá stejnou soukromou cestu; finál
  přechází pouze na session cestu aplikace s názvem souboru, bez podpisu úložiště.
- Přenos čte nejvýše 64 KiB najednou, podporuje `Range` a `HEAD`, nastavuje
  `Cache-Control: private, no-store` a při uzavření uvolňuje spojení i kapacitu.
  Sdílený Redis rozpočet je stejný jako u HLS/FreeFrame: 4 přenosy a 240 požadavků
  za minutu na uživatele, 32 přenosů a 6000 požadavků celkem.
- Caddy odmítá GET/HEAD `/storage/` i s dosud platným podpisem. Zůstává pouze
  podepsaný PUT konkrétního uploadu a OPTIONS; cookies se do úložiště neposílají.
  Podpis části uploadu platí 900 s: umožní opakování přerušeného nahrávání,
  je omezený na klíč, ID nahrávání, číslo části a metodu PUT a nedovolí čtení.
- Regrese: `apps/jrc_storage/tests/`, testy finálního stažení a živý průchod
  čtyř relací v Chromiu `scripts/P1-B03/` (také za místní HTTPS proxy).

## 2026-10-26 — P1-B01

- Review2: Redis cache omezuje spojení i čtení na 1 s; výpadek ochrany vrací 503
  u přihlášení, webových operací i REST/MCP. E-mailová upozornění a souhrny
  zachovávají předponu také v hlavním odkazu a předvolbách. Obnova přijímá staré
  zálohy bez `JRC_MODE`, provozní nastavení se ověřuje odděleně od tajemství.

- Produkční běh používá gunicorn (2 procesy, 4 vlákna), `DEBUG=False` a WhiteNoise
  se statickými soubory připravenými při startu. `JRC_MODE=dev` zachovává vývojový server.
- `JRC_PUBLIC_ORIGIN` a `JRC_BASE_PATH` řídí veřejné odkazy, Django `SCRIPT_NAME`,
  statické soubory, přihlášení/odhlášení, cookie cesty a předání vstupenky FreeFrame.
  Prázdná předpona podporuje kořen domény. Odkazy upozornění fungují také pro starší data;
  nová upozornění ukládají cestu bez montážní předpony. E-mailové odkazy mají předponu jednou.
- S3 média se podepisují pro veřejný původ a přenášejí přes `$BASE/storage` na společném
  vstupu. Caddy odstraní jen transportní předponu; podpis původní cesty a Host zůstává platný.
- Middleware přijímá HTTPS/IP hlavičky jen od `jrc-proxy`, ostatním je odstraní.
  IP se nepoužívá pro limity přihlášených ani přihlašovacích formulářů. HTTPS zapíná Secure cookies a HSTS bez subdomén/preload;
  CSRF a povolené hosty se odvozují z veřejného původu. Django admin je na bráně nedostupný.
- Opravy review: login/reset/registrace mají oddělené limity na normalizovaný účet
  a celou instanci; provozní cache je sdílená přes Redis mezi procesy. Platné REST/MCP
  klíče i OAuth přístupy se ověřují nezávisle na chybných pokusech ze stejné IP;
  následují limity na klíč/uživatele a společný rozpočet 60 000 požadavků/minutu.
- Pozvánky, návrat na přihlášení, mazání a dynamické adresy composeru používají
  pojmenované routy a zachovávají předponu také po prvním automatickém uložení.
- Ověření: nové testy `tests/test_jrc_proxy.py`, společný E2E průchod a místní HTTPS proxy
  v `scripts/P1-B01/`; žádné připojení ke skutečným sociálním sítím.


## 2026-10-25 — F10-B03a

- Nastavení JR Content vynucuje registraci jen na pozvánku; veřejná registrace
  bez pozvánky účet nevytvoří. Stránka About & license zobrazuje oznámení o
  dostupnosti zdrojového kódu a krátkou revizi Gitu předanou příkazem `make`.

Základ: Brightbean Studio `48801fdcd1009e6ed4863fa9942222a478a297e2`, import F2-B01.
Licence této odvozené verze: AGPL-3.0; původní licence a autorská práva zůstávají zachována.

## 2026-10-25 · F8-B02

- Detail obsahu má kartu Publish s posledním uloženým popiskem každého zapnutého kanálu, kopírováním bez HTML, plánovaným časem v časovém pásmu klienta a možností stáhnout finální video.
- „Mark as published“ je serverově omezené na členy s `publish_directly`, schválený/naplánovaný kanál, uložený popisek a případné hotové finální video. Zapisuje `ManualPublication`, mění stav kanálové kopie a ukazuje akci v historii; volitelný odkaz přijímá pouze HTTPS.
- Stažení používá `FreeFrameUserClient` jménem přihlášeného člena a ověří krátkou podepsanou adresu úložiště. Přístupový token FreeFrame se do prohlížeče ani URL předat nesmí.
- Vizuální scénář a snímky 1440/390 px jsou v `scripts/F8-B02/` a `ops/screenshoty/F8-B02/`.

## 2026-10-24 · F5-B05

- Nahrání verze videa z karty Video (`templates/jrc_production/content_detail.html`, `apps/jrc_production/views.py`:
  jen doplnění kontextu karty). Samotná funkce je v naší aplikaci `apps/jrc_video`: `uploads.py` (3 kroky FreeFrame
  jménem přihlášeného uživatele), `upload_views.py` + `urls.py` (JSON adresy `…/content/<id>/video/…`), `static/jrc_video/upload.js`
  (části souboru jdou z prohlížeče přímo do úložiště), modely `VideoAsset` a `VideoVersion` (migrace 0004).
- Zásah do původního kódu: `config/urls.py` (jedna řádka `include("apps.jrc_video.urls")` ve větvi JR Content, s datovanou hlavičkou).
- Zámek výměny vstupenky v `FreeFrameUserClient` je pro každého uživatele zvlášť (dřív jeden společný zámek držený
  po dobu volání sítě). Dvě karty jednoho uživatele vymění vstupenku jen jednou, dva lidé se neblokují.
- Oprávnění je ověřené na serveru při každém kroku: role FreeFrame `editor` (owner, manager, editor, contributor bez vlastní role)
  a právo upravovat tento obsah; client, viewer a vlastní role nahrát nemohou ani přímým požadavkem.
- Limit videa `JRC_VIDEO_MAX_UPLOAD_BYTES` (výchozí 4 GiB; stejné číslo dostává FreeFrame jako `MAX_UPLOAD_BYTES`) a povolené
  přípony `.mp4 .m4v .mov .webm .mkv`; typ se určuje podle přípony, ne podle údaje prohlížeče.
- Nastavení stránky (CSP) a CORS úložiště beze změny: `connect-src` už obsahuje přesný původ úložiště (F2-B05)
  a CORS bucketu `jrc-video` dovoluje PUT z původu aplikace.
- `apps/jrc_video/services.py`: `video_role()` (převod role člena na roli FreeFrame) sdílí synchronizace i nahrávání.

## 2026-10-24 · F2-B14

- `templates/media_library/_tag_input.html`: odstraněn vložený skript z panelu detailu načítaného přes HTMX.
  URL pro ukládání a našeptávání štítků se předávají přes datové atributy.
- `static/js/media-library.js`: komponenta `tagInput` je dostupná jako statický JavaScript; stránka
  přímého detailu načítá stejný soubor jako hlavní knihovna médií.
- `apps/media_library/tests/test_tag_endpoints.py`: regrese ověřuje panel bez vloženého skriptu a načtení
  komponenty na přímé stránce detailu.
## 2026-10-24 · F5-B04

- `jrc_video`: smazání uživatele ukládá ve stejné transakci trvalý požadavek deaktivace
  bez cizího klíče na uživatele (`VideoAccountRevocation`, migrace 0003). Po uložení se
  účet FreeFrame deaktivuje ihned; při výpadku požadavek přežije smazání lokálního účtu.
  Vrácení transakce neodvolá přístup dosud existujícímu uživateli.
- Existující worker každou minutu volá `jrc_sync_freeframe --pending`: přednostně deaktivuje
  osiřelé účty, pak opakuje změny účtů, rolí a členství. Úloha se zakládá idempotentně po
  migraci; při výpadku se dál opakuje a nemaže neúspěšné značky. Worker nepotřebuje klíč SSO.
- Regresní testy v `apps/jrc_video/tests/test_sync.py`; živý průchod obou aplikací
  `scripts/F5-B04/check-permissions.py` běží jen v ověřovacím projektu se správným portem.

## 2026-10-24 · F5-B03

- Po review: odhlášení POST vydá na 60 s jednorázové oprávnění v `#grant=…` a SHA-256
  cookie `jrc_logout_binding` (SameSite=Strict, `/video`), aby FreeFrame automaticky
  odhlásilo pouze tento chráněný průchod. Přímá návštěva FF vyžaduje potvrzení.
  Cíle vstupenek jsou omezené na `/projects`, `/assets`, `/notifications`, `/settings`
  a jejich podcesty; např. `/login?from=https://…` se odmítne už před vydáním vstupenky.
- `apps/jrc_video/views.py`, šablony a cesty v `config/urls.py`: `/video-sso/` zachová návrat
  po přihlášení Brightbean, GET nabídne potvrzení, pouze POST s CSRF vydá webovou vstupenku
  přihlášenému členovi aktivního workspace. Přesměrování ji předá jen ve fragmentu
  `/video/jrc-sso#ticket=…`; odpověď se neukládá do cache. Cookie SameSite=Strict na 60 s
  obsahuje jen SHA-256 vstupenky a brání podstrčení přihlášení z jiného prohlížeče.
- `tickets.is_safe_next`: odmítá také procentní kódování, fragmenty, zdvojená lomítka a tečkové
  segmenty. Povolená je absolutní cesta uvnitř FreeFrame bez předpony `/video`, např.
  `/projects/<id>?embed=1`. Neplatný cíl vrátí 400, chybějící synchronizace obecnou 503.
- JR Content `/accounts/logout/`: GET potvrzení, POST s CSRF odhlásí Brightbean a pokračuje
  přes pevnou `/video/jrc-logout`, která odstraní přihlášení FreeFrame. Parametr `next` se ignoruje.
- `templates/account/login.html`: skryté pole `next` podle aktuálního rozhraní allauth zachová
  návrat na `/video-sso/` po přihlášení (původní neexistující `redirect_field` jej zahazovalo).
- `apps/jrc_video/tests/test_sso.py`: regresní testy vydání, vazby na prohlížeč, CSRF, cest a odhlášení.
## 2026-10-24 · F7-B01 — opravy bezpečnostního review

- Detail obsahu, editor, kalendář, portál a odpovědi po změně komentáře používají
  společný výběr viditelných vláken včetně libovolně vnořených odpovědí. Client
  i viewer čtou pouze externí komentáře; skrytý či smazaný předek skryje celé vlákno.
  Šablony čtou pouze vybrané odpovědi. Mazání kontroluje viditelnost i vazbu
  komentáře na obsah a klienta z URL, také při přímém volání služby.
- Upozornění na změny, odmítnutí a zmínku ověřují viditelnost poznámky a aktuální
  přístup příjemce při vytvoření, čtení i doručení (také opakovaném a souhrnném).
  Nepřístupnou citaci nahradí obecný text; stará upozornění bez uložené viditelnosti
  se bezpečně posuzují jako interní. Změna role autora viditelnost poznámky nemění.
- Přílohy komentářů ověřují i viditelnost celého nadřazeného vlákna; nepřístupné
  vracejí 404 před otevřením souboru. Odpověď zakazuje uložení do mezipaměti.
  Autor po změně role na client/viewer nemůže upravovat interní komentář.
- `apps/approvals/test_note_privacy.py`: regrese pro client/viewer, autora obsahu,
  interní odpovědi i změny rolí, historii a zásuvku upozornění, e-mail, webhook a souhrn.

## 2026-10-24 · F7-B01

- `StageChange` a `ApprovalAction` ukládají při akci roli autora a viditelnost poznámky.
  Historie používá uloženou viditelnost i po změně role, odchodu nebo smazání autora.
  Migrace starých záznamů nastaví bezpečně interní viditelnost a neznámou historickou roli.
- Formulář popisku i jeho zápis používají stejnou kontrolu jako scénář: owner, manager
  a editor mohou upravovat všechny texty, contributor jen své; client a viewer jen čtou.
  Po ztrátě práva upravovat odmítne i textová služba čtení vlastního konceptu.
  Čtení porovnání a záložky Video je dostupné všem členům klienta. Video zatím nemá zápis
  (přehrávač je samostatný blok). Vlastní role se u textů řídí svými oprávněními.
- Pro nástěnku, detail, komentáře a scénář vrací cizí či archivovaný klient 404.
  Zakázaná akce má stránku 403 s vysvětlením a odkazem na nástěnku, bez textu výjimky.
  Služba čtení komentářů nevrací žádná data nečlenovi ani neaktivnímu uživateli.
- Regrese pokrývá všech šest rolí v HTML, scénáři, porovnání a skutečném REST API
  (včetně dříve vydaného klíče po změně role); interní poznámky, komentáře a odpovědi
  zůstávají klientovi skryté. Stávající výjimka zakládání místního obsahu pro klienta
  nemění obecné oprávnění `create_posts` ani práva k interním poznámkám API.

## 2026-10-22 · F2-B01

- `config/settings/jrc_offline.py`: vypnutí Sentry, Unsplash, Intelligence, Google přihlášení,
  externího Redis a pošty ven před importem základu; společný seznam našich aplikací.
  Upstream nemá samostatnou telemetrii; jediný nalezený monitorovací klient je Sentry.
- `config/settings/jrc.py`: lokální vývoj, databáze `brightbean`, tajemství jen z prostředí,
  konzolová pošta, místní média, vypnuté poskytování sociálních sítí (vypínač využije F2-B07).
- `config/settings/jrc_test.py`: testovací nastavení upstreamu se stejnými našimi aplikacemi
  a vypnutými odchozími integracemi. Nastavení jednotlivých funkcí mohou testy dočasně přepsat.
- `tests/test_jrc_settings.py`: kontrola, že ani předaná konfigurace externích integrací
  nespustí Sentry a nezapne jejich běh v nastavení JR Content.
- `.dockerignore`: do sestavení se nepřenášejí místní tajemství, média, závislosti ani výstupy.

Stávající soubory upstreamu se v tomto bloku nemění. Původní Dockerfile se používá beze změn.
Compose, založení databáze a příkazy vývoje jsou v kořeni JR Content, mimo upstream podsložku.

## 2026-10-23 · F2-B07

- `apps/jrc_channels/`: nová aplikace s profilem `ChannelProfile` (`manual`/`custom`), službou
  `create_manual_channel` bez OAuth a bez plánování statistik, službou `set_channel_enabled`
  a ochranou stavu a tokenů při `SocialAccount.save()`. Vypnutí skryje kanál ve výběrech
  Brightbean a zachová dosavadní příspěvky. Hromadné `QuerySet.update()` signály Djanga
  obchází; pro místní změny stavu je povinná naše služba.
- `apps/jrc_channels/migrations/0001_initial.py`, `0002_hide_custom_oauth.py`: tabulka profilů
  a skrytí vlastního kanálu na stránce připojení přes OAuth.
- `apps/credentials/models.py`, `apps/credentials/migrations/0006_*.py`,
  `apps/social_accounts/migrations/0026_*.py`: volba `custom` v existujících polích sítí.
  Poskytovatel pro vlastní kanál se neregistruje.
- `config/settings/jrc_offline.py`: registrace naší aplikace ve vývojovém i testovacím nastavení.
  Nastavení `jrc.py` a `jrc_test.py` již z F2-B01 obsahují vypnutý přepínač sítí.
- `providers/__init__.py`: `ProvidersDisabledError(ValueError)`; vypínač
  `JRC_SOCIAL_PROVIDERS_ENABLED` zastaví vytvoření poskytovatele před jeho inicializací.
  Bez nastavení vypínače zůstává původní chování upstreamu.
- `apps/publisher/engine.py`: běžná publikace i opakované pokusy vyřadí profily `manual` a `custom`;
  jejich plánované příspěvky čekají na ruční publikaci.
- `apps/composer/views.py`: Pinterest a TikTok při vypnutých sítích vracejí HTTP 200
  s `available: false`, prázdnými možnostmi a srozumitelným důvodem.
- `apps/social_accounts/youtube_compliance.py`: `ProvidersDisabledError` ukončí i následné
  mazání starých OAuth dat. Regresní test prokázal, že bez této výjimky by původní kontrola
  po 29 dnech smazala ruční YouTube kanál i jeho obsah; zákaz poskytovatele se nesmí vykládat
  jako neplatný souhlas skutečného účtu.
  Oprava po review: `purge_connection`, `purge_organization`, denní úloha, `check_connection`
  i přímý úklid starých dat vynechávají účty s místním profilem. Ochrana nezávisí na vypínači
  poskytovatelů a platí také pro dříve naplánované úlohy a explicitně předaného poskytovatele.
  Naplánování zrušení organizace tak během ochranné lhůty zachová ruční YouTube i jeho příspěvky.
- `conftest.py`: původní testy poskytovatelů a integrací je mají dočasně zapnuté, aby mohly dál
  ověřovat původní funkce s náhradami síťových odpovědí. Nastavení běžící aplikace se nemění.
  `apps/jrc_channels/tests/conftest.py` ponechává u našich testů vypínač vypnutý.
- `apps/social_accounts/tests/test_models.py`: vlastní kanál ověřuje nepřítomnost OAuth
  poskytovatele a souhlasu k odvolání místo jeho povinného vytváření.
- `apps/social_accounts/tests/test_sqlite_oauth_refresh.py`: izolované testovací databáze
  vytvářejí při zapnuté aplikaci také tabulku profilů, kterou čte ochranný signál.
  Původní ověření souběžné obnovy tokenů zůstává včetně všech osmi původně selhávajících případů.
- `apps/jrc_channels/tests/`: ověření založení, ochrany a vypnutí kanálů; statický průchod AST
  (strom struktury zdrojového kódu) s přesným seznamem dosavadních HTTP volání a jedinou výjimkou
  pro čtení `auth_type` v `social_accounts/views.py`; dynamické ověření úloh, signálu statistik,
  publikace, obou endpointů composeru a inboxu se zákazem síťových spojení.
  Oprava po review: statický audit sleduje i anotovaná přiřazení, řetězce aliasů,
  `getattr`, `importlib.import_module` a `__import__`; dynamická ochrana blokuje také
  `socket.getaddrinfo` a `socket.create_connection`. Pinterest endpoint se ověřuje
  na původním typu účtu. Služba ručních kanálů nově přijímá výhradně IG, FB, oba druhy
  LinkedIn, TikTok, YouTube a `custom`; ostatní sítě odmítne ještě před uložením účtu.

## 2026-10-23 · F2-B10

- `apps/jrc_ui/`: přepínače funkcí, kontrola přímých adres před přihlášením a CSRF,
  kontext šablon bez onboardingu, vlastní stránka About a místní úplný text licence.
  Přidané testy ověřují GET/POST blokování, hlavní obrazovky a vypnutí RSS bez DNS/HTTP.
  Po review společný seznam `FEATURE_SURFACES` přiřazuje webové cesty, REST prefixy
  a MCP nástroje k týmž vypínačům; vyhodnocuje se při každém požadavku.
  `tests/test_api_features.py` ověřuje i platný API klíč, všechny operace inboxu/odpovědí
  a statistik, obě MCP adresy, dávky, notifikace a vratnost přepínačů.
- `config/settings/jrc.py`: `JRC_FEATURES` vypíná inbox, statistiky, Trustpilot,
  onboarding/Get started, nápady, klientský portál, Intelligence, připojení sítí,
  Unsplash, RSS a externí přihlášení (Google, jehož klíč je už vypnutý od F2-B01). CSP povoluje pouze místní zdroje; obrázky a média také data/blob.
- `config/settings/jrc_test.py`: stejná vrstva rozhraní; původní testy mohou nadále
  testovat upstream funkce (`JRC_FEATURES = {}`); naše sada explicitně přepíná
  `MVP_FEATURES`, stejně jako skutečně běžící aplikace.
- `config/urls.py`: přidané `/about/` a `/about/license/`, pouze s nastavením JR Content.
- `apps/composer/views.py`: RSS při vypnutí končí před DNS a HTTP požadavkem.
- `apps/api/api.py`: název dokumentace API JR Content; kontrola vypnutých REST funkcí
  před ověřením klíče, i bez middleware.
- `apps/mcp/tools.py`: stejný dynamický filtr při výpisu i vyhledání nástroje;
  vypnuté nástroje inboxu a statistik nelze objevit ani přímo zavolat přes MCP.
- `apps/social_accounts/tests/test_views.py`: očekávané texty potvrzení odpojení
  používají JR Content; věcné kontroly jednotlivých typů odpojení zůstávají stejné.
- `templates/base.html`: podmíněná navigace, skryté nápady/onboarding/Trustpilot,
  místní JS/CSS místo CDN, značka a favicon JR Content, odkaz na About a licenci.
- `templates/account/login.html`, `templates/account/signup.html`: skryté nefunkční externí
  přihlášení; přímé Google login/callback URL jsou také vypnuté.
- `templates/layouts/workspace_settings.html`: skrytý klientský portál.
- `templates/calendar/partials/_no_channels_empty_state.html`: místní vytvoření příspěvku
  nahrazuje tlačítko připojení sítě, když je tato funkce vypnutá.
- `templates/composer/compose.html`: skrytý Unsplash, návrat do kalendáře místo nápadů.
- `templates/social_accounts/list.html`, `templates/social_accounts/partials/_account_card.html`:
  skryté připojení, opětovné připojení a obnovení webhooků.
- `templates/ninja/swagger_cdn.html`: místní Swagger JS/CSS a favicon, vypnutý vzdálený
  validátor. `static/vendor/`: konkrétní verze flatpickr, Chart.js, SortableJS a Swagger UI,
  jejich původní licence/NOTICE a kontrolní součty v přiloženém README. Ze Swagger CSS
  a Chart.js odstraněny pouze odkazy na nepřibalené vývojové mapy, které blokovaly čisté sestavení.
- `static/img/jrc-logo.svg`, `templates/jrc_ui/`: vlastní značka, informace o odvozené
  verzi a licence; zachován odkaz na původní Brightbean Studio. Původní logo a upstream
  kód zůstávají ve zdrojích. Hlavičky označují upravené soubory a datum.
- Ostatní upravené HTML šablony (`account/`, `accounts/`, `analytics/`, `approvals/`,
  `calendar/`, `client_portal/`, `composer/`, `credentials/`, `intelligence/`, `layouts/`,
  `media_library/`, `members/`, `notifications/`, `oauth2_provider/`, `organizations/`,
  `partials/`, `workspaces/`): pouze jméno JR Content v titulcích a textu místo Brightbean,
  případně vlastní logo/favicon. Změněné šablony mají datovanou hlavičku.

Skrytá upstream karta Trustpilot zůstává beze změny (včetně původního textu),
aby ji nadále ověřovaly původní testy; v MVP se vůbec nevykresluje.

## 2026-10-23 · F6-B01

- `apps/jrc_production/views.py`, `templates/jrc_production/content_detail.html`:
  záložka Caption ukládá samostatné prosté texty kanálů jako verzované dokumenty
  `jrc_texts`, kontroluje limit podle pravidel účtu a promítá uložený text do
  `platform_specific_caption`. Zastaralá karta nebo souběžný koncept vrací chybu
  místo přepsání novější verze; změny mezi posledními verzemi se zobrazují po slovech.
- `apps/jrc_production/tests/test_captions.py`: oprávnění, limit IG včetně emoji,
  vznik verze, kopie do varianty, porovnání slov a odmítnutí zastaralého uložení.

## 2026-10-24 · F6-B02

- `apps/composer/views.py`: kanál s uloženou verzí popisku (karta Caption, F6-B01) zůstává
  v composeru beze změny. `_sync_platform_posts` pro něj nezapisuje `platform_specific_caption`
  (ani prázdnou hodnotou) a ukládá kanálovou kopii bez tohoto sloupce, takže souběžně uložená
  verze se nepřepíše. `compose` předává šabloně `jrc_captions` (text poslední verze, číslo,
  odkaz `?tab=caption`), `preview` bere u takového kanálu text poslední verze místo odeslaného.
  Pomocná funkce `_versioned_caption_by_platform_post` je bez `apps.jrc_texts` prázdná.
- `templates/composer/compose.html`: u takového kanálu pole popisku jen ke čtení a odkaz
  „Edit in Caption tab“; tlačítko „Customize“ a vlastní pole popisku se pro něj nevykreslí.
  Vlastní název u kanálů, které ho podporují, zůstává upravitelný a předvyplněný.
- `templates/composer/partials/preview_panel.html`: náhled Instagramu už popisek nezkracuje
  na 150 znaků (platí limit kanálu), aby ukazoval stejný text jako uložená verze.
- `apps/jrc_texts/services.py`: `latest_saved_captions()` jen pro čtení.
- `apps/jrc_production/views.py`, `templates/jrc_production/content_detail.html`: karta Caption
  ukazuje jen zapnuté kanály klienta (vypnuté mizí, jejich data zůstávají), pole i pro kanál
  zapnutý po založení obsahu (první uložení založí koncept kopie, jen dokud jsou všechny kopie
  koncept) a náhled Instagramu poslední uložené verze.
- Testy: `apps/jrc_production/tests/test_composer_captions.py`.

## 2026-10-23 · F2-B12

- `apps/social_accounts/tests/test_youtube_compliance.py`: retenční test používá čtyři pevné
  okamžiky v časovém pásmu Europe/Prague a datum historie odvozuje z Los Angeles, stejně jako
  úklid aplikace. Výsledek testu tak nezávisí na hodině spuštění.

Žádná upstream funkce, původní licence ani autorské upozornění nebyly odstraněny.
Vypínače lze změnit v našem nastavení bez odstranění nebo obnovení upstream kódu.
Ověřovací skripty a snímky jsou v kořeni JR Content (`scripts/F2-B10/`,
`ops/screenshoty/F2-B10/`), mimo upstream podsložku. Žádné skutečné sociální účty.

## 2026-10-23 · F3-B01

- `apps/jrc_production/`: nové modely `PostProduction` (pouze čtyři výrobní fáze),
  `StageChange` (historie změn) a `ManualPublication` (údaje o ručním zveřejnění kanálové kopie),
  včetně úvodní migrace. Databázové omezení nepovolí uložit schvalovací či publikační stav
  do výrobní fáze. Smazání uživatele zachová historii, smazání příspěvku odstraní jeho rozšíření.
- `apps/jrc_production/services.py`: `pipeline_stage(post)` přesně převádí souhrnný stav
  Brightbean podle ADR-002 b1, výrobní fázi čte jen pro `draft`. Starší koncept bez rozšíření
  čte jako Idea bez zápisu do databáze. `create_content(workspace, title, user)` založí obsah,
  výrobní rozšíření a koncept pro každý zapnutý kanál daného klienta v jedné transakci
  (při chybě se neuloží žádná část). Bez zapnutého kanálu vrátí validační chybu, aby nevznikl
  obsah skrytý v upstream seznamech. Oprávnění řeší volající rozhraní v navazujících blocích.
- `config/settings/jrc_offline.py`: registrace nové aplikace pro běh i testy.
- `apps/jrc_production/tests/`: převody všech stavů včetně vícekanálových kombinací,
  návrat ze schválení do střihu, výběr zapnutých kanálů správného klienta, zrušení neúplného
  zápisu při chybě a životnost historie. Síťová volání jsou v těchto testech blokována.

Stavový automat a modely upstreamu se v tomto bloku nemění. Nástěnka, změny fází přes rozhraní
a služba označení ruční publikace patří navazujícím blokům F3-B02 a F8-B02.


## 2026-10-23 · F3-B02

- `apps/jrc_production/services.py`: `create_content()` sama ověřuje aktivní členství,
  oprávnění zakládat obsah a dostupnost klienta; místní obsah smí založit i vestavěná
  klientská role bez změny globálních oprávnění composeru/API. `move_content()` zamyká
  obsah při přesunu, kontroluje oprávnění, původní fázi a všechny kanálové kopie. Výrobní
  fáze zaznamenává do historie; kontrolu a schválení deleguje službám Brightbean.
  Plánování schválených ručních i vlastních kanálů používá stavový automat Brightbean
  a `sync_post_scheduled_at()`; nepoužívá bránu pro přímé plánování skutečných účtů,
  která odmítá i schválený obsah v povinném schvalovacím režimu. Ruční publikaci
  tato nástěnka nenahrazuje (F8-B02).
- `apps/jrc_production/urls.py`, `views.py`, `templates/jrc_production/board.html`:
  nová nástěnka `/board/` s osmi odvozenými fázemi, filtrem klienta a kanálu,
  formulářem pro založení a přesuny s kontrolou oprávnění. Telefon má volbu zobrazené
  fáze, všechny akce jsou dostupné i bez přetahování. Filtr nikdy nerozšiřuje přístup.
- `config/urls.py`: nástěnka a její akce registrované jen v JR Content nastavení.
- `templates/base.html`: odkaz Content board v navigaci JR Content.
- `apps/jrc_production/tests/`: oprávnění služeb i HTTP (cizí prostor, role, vlastní
  oprávnění, archivovaný klient), filtry, víc kanálů, historie, schvalování včetně
  klientského kroku, atomické plánování, časová pásma, zastaralé přesuny, CSRF.

Upstream role, schvalovací služby a stavový automat zůstávají beze změny.
## 2026-10-23 · F2-B08

- `apps/jrc_channels/forms.py`, `views.py`, `urls.py`, `templates/jrc_channels/`: profil klienta
  s ručním založením kanálu, názvem a odkazem, vratným zapnutím/vypnutím přes službu F2-B07.
  Změny vyžadují členství v daném workspace a oprávnění `manage_social_accounts`; cizí kanál
  nelze upravit přes podvržené ID. Odkazy se jen validují a ukládají, nestahují se ani neověřují DNS.
- `apps/jrc_channels/management/commands/jrc_seed_demo.py`: opakovatelné demo Ella, Instagram,
  Forendors s adresami `example.invalid`, bez hesla a bez skutečných účtů. Volba `--owner-email`
  dá přístup existujícímu místnímu uživateli. Opakování zachová vlastní názvy, odkazy, stav i obsah.
- `config/urls.py`: adresa `/workspaces/<id>/profile/` jen v režimu JR Content.
- `templates/base.html`, `templates/layouts/workspace_settings.html`: dostupný odkaz
  „Client profile“ v hlavní navigaci, nastavení a u kanálů; původní upstream režim zůstává zachovaný.
- `apps/jrc_channels/tests/test_profile.py`, `test_seed_demo.py`: oprávnění, oddělení klientů,
  validace odkazů, vratné vypnutí bez ztráty obsahu a opakované demo se zákazem sítě.
  Vizuální a funkční scénář pro 1440 a 390 px je `scripts/F2-B08/check-profile.cjs` v kořeni projektu.
## 2026-10-23 · F2-B03 (oprava po bezpečnostním review)

- `config/urls.py`: místní knihovna médií už není veřejná. Originály, náhledy
  a historické verze předává chráněnému Django view. Veřejné avatary a ikony
  kontrolují i normalizovanou cestu, aby přes `../` nešlo obejít ochranu knihovny.
- `apps/media_library/file_views.py`: přihlášení a kontrola skutečného vlastníka
  souboru v databázi; členství ve workspace, u společné knihovny členství v její
  organizaci. Neznámé soubory a cizí workspace vracejí 404. Odpovědi zakazují
  ukládání do cache, oprávnění se ověřuje při každém požadavku včetně HEAD.
  Proxy pouze předává požadavek aplikaci a nemá přístup k disku s médii.
- `tests/test_media_routing.py`: anonymní přístup, cizí workspace téže organizace,
  oprávněný člen, originály i všechny náhledy/verze, společná knihovna jiné
  organizace, odvolání členství, odhlášení, osiřelé soubory a obcházení přes
  veřejné cesty. Stávající kontroly routování a ochrany před únikem `.env` zachovány.
## 2026-10-23 · F3-B03

- `apps/jrc_production/views.py`, `urls.py` a `templates/jrc_production/content_detail.html`:
  přidána stránka obsahu s kartami Script, Video, Caption, Approval a History. Historie
  spojuje výrobní `StageChange` a `ApprovalAction`; ostatní připravené karty ukazují prázdný
  stav. Stránka ukazuje souhrnnou výrobní fázi, stav příspěvku, kanály a datum publikace.
- Stránka je čitelná členům workspace včetně klienta. Nečlen dostane zákaz přístupu;
  klient ani divák nevidí interní týmové poznámky. Úprava obsahu odkazuje do původního composeru.
- `config/urls.py` registruje lokální cestu detailu pod workspace.
- `apps/jrc_production/tests/test_content_detail.py` ověřuje admina, klienta, zákaz přístupu
  nečlenovi, citlivost interních poznámek a obě části historie.
- Oprava review: komentáře `ApprovalAction` zobrazí klientovi jen tehdy, když je vytvořil klientský
  nebo čtenářský člen stejného workspace; poznámky interních týmových kroků zůstávají skryté.
  HTTP testy kontrolují obě role a interní `PostComment` se na detailu nevypisuje.

## 2026-10-23 · F4-B01

- `apps/jrc_texts/`: dokumenty scénářů a kanálových popisků, neměnné uložené verze,
  omezení jedné rozpracované verze a unikátního pořadí. Služby ověřují členství v prostoru,
  oprávnění zapisovat a vlastníka rozpracované verze. Editace vychází z konkrétní poslední
  uložené verze; uložení, průběžný zápis a zahození vyžadují UUID a očekávanou revizi.
  Konflikt má `status_code = 409` pro navazující HTTP rozhraní. Shodný obsah novou verzi nezaloží.
  Oprava po review: všechny zápisy vyžadují `create_posts` a autora příspěvku nebo
  `edit_others_posts`, stejně jako composer (vestavěný klient zatím pouze čte).
  Koncept po smazaném uživateli nebo odebrání jeho členství smí zahodit správce prostoru
  (owner/manager či vlastní role s `manage_workspace_settings`), pokud smí upravit příspěvek;
  nový `edit` takový koncept nahradí pod stejným zámkem dokumentu. Živý cizí koncept
  správce nepřevezme a kontrola UUID i revize při zahození zůstává povinná.
- `apps/jrc_texts/migrations/0002_protect_final_versions.py`: PostgreSQL trigger odmítá změnu
  a smazání uložené verze při potvrzení transakce. Odložená kontrola dovolí kaskádu při smazání
  celého dokumentu/obsahu a anonymizaci autora po skutečném smazání jeho účtu. Samostatný
  přímý SQL zásah do uložené verze zůstává zakázaný.
- `apps/jrc_texts/editor/`: serverové schéma Tiptap a převod Markdownu převzaté z prototypu F1-B03.
  Python spouští omezený místní Node proces s JSON přes standardní vstup/výstup, bez sítě.
  `Dockerfile` instaluje uzamčené závislosti a skripty do `/opt/jrc-texts`, mimo zdrojový bind mount.
- `config/settings/jrc_offline.py`: registrace aplikace při běhu i testech.

Editor v rozhraní, porovnání verzí, kopie popisku do Brightbean a HTTP/MCP rozhraní patří dalším blokům.
## 2026-10-23 · F5-B01

- `apps/jrc_video/`: vazby `VideoProject` (workspace → projekt) a `VideoAccount`
  (uživatel → účet), migrace a synchronizace přes interní API servisním účtem.
  Signály členství, profilu uživatele a archivace klienta se provádějí po potvrzení
  databázové změny. Odstranění účtu/prostoru nejprve odebere vzdálený přístup;
  média FreeFrame zůstávají zachovaná. Neznámé a vlastní role dostanou pouze viewer.
- Převod rolí dle ADR-003: owner/manager/editor/contributor → editor, client → reviewer,
  viewer → viewer. Synchronizace odstraní i přebytečná vzdálená členství, zachová
  servisního vlastníka a udržuje projekty neveřejné. Blokování účtu vypne účet FreeFrame.
- `python manage.py jrc_sync_freeframe` opraví všechny existující účty, projekty a členství;
  `--pending` zpracuje jen uložené neúspěšné změny `VideoSyncRequest`. Při chybě vrátí nenulový
  kód a záznam ponechá k opakování. Po obnovení dostupnosti API spusť příkaz znovu.
  Při výpadku API změna členství v Brightbean zůstává uložená a vzdálená oprávnění se
  změní až při úspěšné opravě. Pravidelné automatické opakování tento blok nezavádí.
  Selhání po uložení (např. blokace uživatele bez členství) se jen zapíše do logu,
  uživatel nedostane chybovou stránku.
- Přístupové a obnovovací tokeny se sdílejí jen v paměti procesu; neukládají se do DB,
  logů ani KB. Heslo servisního účtu přichází pouze z prostředí Dockeru. HTTP klient
  používá časové limity, nesleduje přesměrování a do chyb nekopíruje těla odpovědí.
- `tests/test_sync.py`: role, opakování, oprava členství, blokace, archivace, odstranění,
  transakce, neúspěšné pokusy, bezpečné chyby a obnova tokenu. Živé ověření obou aplikací
  je `scripts/F5-B01/check-sync.sh` v kořeni JR Content (jen projekt `jrc-f5b01`).
- `apps/jrc_channels/tests/test_network_inventory.py`: eviduje nový interní HTTP vstup
  `FreeFrameClient._send`, směrovaný pevně na službu `jrc-ff-api:8000` bez přesměrování.
- Oprava review (F5-B01): chyba jednoho účtu nebo člena nezastaví synchronizaci ostatních.
  Odebírání členů běží první a každý krok samostatně; chyby se posbírají, `VideoSyncRequest`
  zůstane k opakování a na konci se vrátí jedna souhrnná chyba (`last_error` max. 255 znaků).
  Účet s neúspěšným PUT, ale známou vazbou, se dál odebírá/omezuje podle Brightbean, nic navíc
  nedostane. `VideoAccount` se ukládá v krátké samostatné transakci hned po úspěšném PUT.
- `VideoAccountSyncRequest` (migrace 0002): záznam k opakování pro účet bez členství
  (blokace); `--pending` ho opraví. Smazání uživatele volá `POST /jrc-sync/accounts/{id}/deactivate`
  i bez místní vazby (podle odvozeného UUID, nikdy podle e-mailu). Bez vazby selhání smazání
  nezastaví (zapíše se varování), s vazbou ano.
- Při startu varování v logu, když chybí `JRC_FF_SYNC_EMAIL` nebo `JRC_FF_SYNC_PASSWORD`
  (synchronizace je pak vypnutá). Hodnoty se nevypisují.
- Provozní poznámka: plná synchronizace (`jrc_sync_freeframe` i každá změna prostoru)
  odebere z projektu FreeFrame i členy přidané ručně mimo JR Content.

## F2-B11 — offline provoz

- `Dockerfile`: sestavení Tailwindu používá `npm ci --no-audit --no-fund`, bez
  odesílání kontroly závislostí do npm a bez hlášení o příspěvcích.
- Běhové proměnné pro vypnutí telemetrie a hlášení npm/pip předává společný Compose.

## 2026-10-23 · F4-B02

- Karta Script v detailu obsahu používá místně sestavený Tiptap: nadpisy, tučné písmo,
  kurzíva, seznamy, checklist a historie úprav. Edit text / Save / Discard, explicitní
  Resume editing po návratu, průběžný zápis konceptu, seznam neměnných verzí a čtení starších.
- `apps/jrc_texts/views.py`, `urls.py`: přihlášené místní HTTP rozhraní pouze pro scénář
  konkrétního příspěvku. Každý požadavek ověřuje členství; zápisy navíc původní služby,
  CSRF, UUID a revizi konceptu. Čtení nic nezakládá, cizí koncept neposílá text a odpovědi
  se neukládají do cache. Klient čte uložené verze. Obnova osiřelého konceptu nabízí
  stejná oprávnění správce jako F4-B01.
- Prohlížeč řadí průběžné zápisy před Save/Discard, varuje při odchodu s nezapsaným
  textem a při chybě uchová text k opakování či zkopírování. Konflikt druhé karty
  zablokuje zápis; informace o úpravách jiného člena se obnovuje při neaktivním editoru.
- `Dockerfile` a kořenový `Makefile`: npm/esbuild sestaví editor do místního souboru,
  přenos do worktree stejně jako Tailwind; žádná CDN ani nové požadavky na internet za běhu.
- HTTP regrese v `apps/jrc_texts/tests/test_script.py`; skutečný Chromium průchod,
  vymyšlená data a snímky při 1440/390 px v `scripts/F4-B02/`.
## 2026-10-23 · F3-B04

- `apps/approvals/models.py`, migrace `0004_*`: výchozí viditelnost týmového komentáře je interní;
  přibyl stav vyřešeno.
- `apps/approvals/comments.py`, `views.py` a `templates/approvals/partials/comment_form.html`:
  služba komentářů používá interní výchozí hodnotu pro tým, vynucuje externí viditelnost klienta,
  nepovoluje odpověď do cizího vlákna a filtruje interní odpovědi klientům.
- `apps/jrc_production/` a `templates/jrc_production/content_detail.html`: detail obsahu má záložku
  komentářů, odpovědi a uzavření/obnovení vlákna pro členy s oprávněním schvalovat. Klient může
  přidávat komentáře a odpovědi, ale nevidí interní obsah ani ovládání vyžádání změn.
- `apps/jrc_production/tests/test_content_detail.py`: HTTP ověření interního výchozího nastavení,
  odpovědí, řešení vlákna a hranic klienta.
## 2026-10-23 · F5-B02

- `apps/jrc_video/tickets.py`: `issue_ticket(user, audience="web"|"api", next_path=None)` vystaví
  vstupenku pro FreeFrame (formát a pravidla v `freeframe/JRC-CHANGES.md`, F5-B02). Vstupenku dostane
  jen aktivní uživatel (ověřeno znovu v DB, ne podle starého objektu) se synchronizovaným
  `VideoAccount`; `next` jen pro `web` a jen jako cesta uvnitř FreeFrame. Klíč `JRC_FF_SSO_SECRET`
  čte `config/settings/jrc.py` z prostředí; dostává ho jen `jrc-bb-web` (worker ne). Bez klíče
  (kratšího než 32 znaků) se vstupenka nevydá.
- `apps/jrc_video/client.py`: `FreeFrameUserClient(user).request(method, path, payload)` volá API
  FreeFrame jménem uživatele (podklad F5-B05). Vymění vstupenku `api` přímo na `jrc-ff-api:8000`,
  přístupový token drží jen v paměti procesu do minuty před vypršením, po 401 jednou zkusí novou
  vstupenku. Před každým voláním ověří, že uživatel není zablokovaný (i když FreeFrame ještě
  synchronizaci nedostal). Odmítne odpověď s obnovovacím tokenem a cestu, která nezačíná `/`
  (ochrana proti přesměrování na jiný server; platí i pro servisního klienta).
- `tests/test_tickets.py`: obsah a podpis, nové `nonce`, cíle a `next`, zablokovaný, smazaný
  a nesynchronizovaný uživatel, chybějící klíč, společný testovací vektor s FreeFrame, přímé volání
  bez hlavičky a přesměrování, opakované použití tokenu, oddělení uživatelů, obnova po 401,
  vadné odpovědi, vstupenka ani token v chybách a logu.
- Kořen JR Content: `JRC_FF_SSO_SECRET` v `.env.example`, `scripts/init-env.cjs` (96 hex znaků,
  zachová existující hodnotu), `docker-compose.yml` (jen `jrc-bb-web` a `jrc-ff-api`), `Makefile`
  (`ADMIN_COMPOSE`). Živý test `scripts/F5-B02/check-ticket.sh` (jen `jrc-f5b02`).

## 2026-10-24 · F2-B05 — úložiště S3

- `config/settings/jrc.py`: média v soukromém bucketu Garage `jrc-app` (vlastní klíč jen pro
  tento bucket). Server používá vnitřní adresu `jrc-s3:3900`, prohlížeč dostává podepsané adresy
  platné 15 minut na místní bránu S3 (`JRC_S3_PUBLIC_URL`). `/media/` se už neobsluhuje
  (`SERVE_MEDIA = False`). CSP `img-src`, `media-src`, `connect-src` doplněna jen o přesný původ
  S3, vynucená. Podepsaný POST pro nástroje MCP je vypnutý (mířil by na vnitřní adresu).
- `config/settings/jrc_offline.py`: registrace `apps.jrc_storage`; `STORAGE_BACKEND=local`
  pro import základu zůstává, aby base.py nedoplnil do CSP `https://` bez portu.
- `apps/jrc_storage/`: `JrcS3Storage` (podpis pro adresu prohlížeče, provoz přes vnitřní adresu),
  příkazy `jrc_configure_s3` (CORS bucketu jen pro původ aplikace, GET/HEAD) a
  `jrc_migrate_media_to_s3` (jednorázová kopie místního svazku do S3; místní soubory se nemažou).
  Oprava po review: existující objekt v S3 se nikdy nepřepisuje; dokončení se zapíše značkou
  `.jrc/media-migration-complete.json` v bucketu až po úplném bezchybném průchodu a pak už příkaz nic
  nekopíruje (stará záloha neobnoví vyměněná ani smazaná média). Přerušená migrace pokračuje,
  nečitelný adresář je chyba s cestou, vynechá se jen provozní `.jrc-working-dir` (média s tečkou ne).
  Oba spouští `jrc-bb-migrate` při každém `make up`.
- `apps/media_library/storage.py`: `is_s3_backend()` uznává i podtřídy S3 backendu (kontrola MRO).
- `templates/media_library/asset_edit.html`: Cropper s `checkCrossOrigin: false`. Jinak by přidal
  k podepsané adrese `?timestamp=` a S3 by obrázek odmítl (403). Ořez dělá server podle `getData()`.
- Testy: `apps/jrc_storage/tests/` (podpis pro veřejnou adresu, kopie médií, CORS, nastavení a CSP).

## 2026-10-24 · F6-B02 — opravy po review

- Composer odmítá odebrání kanálu s historií popisku před jakoukoliv změnou, včetně
  autosave se zastaralým seznamem. Chyba žádá obnovení composeru a je vidět i na mobilu.
  Samotné mazání navíc kopie s textovým dokumentem vynechává.
- Běžné uložení a autosave drží zámek příspěvku po celou transakci, stejně jako karta
  Caption; první uložení popisku se nemůže ztratit kvůli dříve načteným hodnotám composeru.
- U zamčeného popisku zůstává název kanálu upravitelný a předvyplněný; pokud ho požadavek
  neposílá, server stávající název zachová. Prázdné pole stále umožňuje název zrušit.
- Vazba TextDocument → PlatformPost používá RESTRICT místo CASCADE: nelze samostatně
  smazat kopii s historií, ale výslovné smazání celého příspěvku funguje dál.

## 2026-10-24 · F4-B03

- Karta Script porovnává dvě uložené verze; výchozí jsou předposlední a poslední.
  U obou uvádí autora a čas uložení. Výběr zůstává zachovaný při pravidelném obnovení.
  Porovnání používá stejná oprávnění jako čtení scénáře a nepřijímá koncept ani cizí dokument.
- `apps/jrc_texts/editor/diff.mjs`: převzatý prototyp porovnání bloků a slov, včetně
  formátování, zaškrtnutí úkolu a změny počátku číslovaného seznamu. Výstup escapuje text
  i atributy; odkazy povoluje pouze http(s) a mailto. Přidané části jsou zelené,
  smazané červené a přeškrtnuté; panel obsahuje legendu a funguje i na mobilu.
- Přesně uzamčený `diff@9.0.0` se instaluje stávajícím `npm ci --ignore-scripts`
  pouze při sestavení obrazu. Porovnání má limit 250 000 B pro oba dokumenty dohromady
  a společný časový rozpočet 1 s; příliš složité změny zobrazí vysvětlení.
- Node regrese běží přes pytest v obrazu aplikace; HTTP testy ověřují volbu verzí,
  metadata, oprávnění a velikost. Snímky porovnání při 1440 a 390 px jsou
  `ops/screenshoty/F4-B03/compare-1440.png` a `compare-390.png`.

## 2026-10-24 · F6-B01a

- `templates/jrc_production/content_detail.html`: z karty Caption odstraněn vložený skript počítadla znaků
  (CSP ho blokovala); načítá se statický soubor s nonce.
- `apps/jrc_production/static/jrc_production/caption-counter.js`: stejná logika počítání (data-limit,
  data-escaped-chars), beze změny chování.
- `apps/jrc_production/tests/test_captions.py`: regrese, že karta nemá vložený skript bez nonce.

## 2026-10-24 · F8-B01 — kalendář výrobních fází

- Kalendářní čipy v měsíčním, týdenním, denním a seznamovém zobrazení používají fázi `pipeline_stage()`
  se stejnými názvy a barvami jako nástěnka; vedou na detail obsahu.
- Kalendářní filtry, čipy, sloty i seznamový přehled skrývají vypnuté kanály JR; běžné upstream účty bez profilu JR zůstávají kompatibilní s původními Publish záložkami.
- Přehled „Waiting for me“ ukazuje týmu položky čekající na interní kontrolu a žádosti klienta o změny; klientovi
  jeho položky čekající na schválení. Přehled je omezený na aktuálního člena a klienta a nezobrazuje texty poznámek.
- Přidány testy fáze, viditelnosti kanálu a rolí pro čekající položky.

## 2026-10-24 · F9-B01 — REST API pro texty, fáze a komentáře

- Nový `apps/api/routers/content.py`, připojený v `apps/api/api.py` pod `/api/v1/posts/{id}/…`:
  `script` (GET, POST), `captions` (GET seznam), `captions/{kopie kanálu}` (GET, POST, PATCH),
  `stage` (GET, POST) a `comments` (GET, POST). OpenAPI popis je v `api.py` a u jednotlivých tras.
- Routy samy nic nerozhodují: scénář a popisek jdou přes `apps/jrc_texts/services.py`
  (verze, `base_version`, konflikt 409), fáze přes `move_content` (`expected_stage`) a komentáře přes
  `get_visible_comments` / `create_comment`. Klíč jedná jako jeho vydavatel v pracovním prostoru klíče,
  zúžený právy, která klíč dostal (`_KeyMembership`); klíč bez `create_posts` a `approve_posts` nic nezapisuje.
  Obsah jiného prostoru nebo s kopií kanálu mimo seznam účtů klíče je 404.
- `apps/jrc_texts/services.py`: nová `save_caption()` (stejná pravidla jako karta Caption, limit kanálu,
  nová verze, kopie do `platform_specific_caption`); `create_document()` přijímá `source` (`api`).
  Karta Caption zůstává beze změny.
- Žádná jiná cesta API ani MCP `platform_specific_caption` nezapisuje a kopii kanálu nemaže
  (trasy mazání neexistují); hlídá to test `test_no_other_api_path_rewrites_or_deletes_a_versioned_caption`.
- Audit: selhání těchto tras se zapisují jako `script.*`, `caption.*`, `stage.*`, `comment.*`.
- Testy: `apps/api/tests/test_content_api.py`.
- Opravy po review F9-B01: komentování přes API vyžaduje klíč s `create_posts` nebo `approve_posts` (klíč jen
  s `view_analytics` a klíč vieweru jsou jen ke čtení) a platí zúžení právy aktuální role vydavatele.
  `apps/api/routers/posts.py`: u kanálů JR Content (s profilem kanálu) `POST /posts` s
  `platform_overrides[].caption` a `PATCH /posts/{id}` s `caption` vrací 422 s odkazem na
  `/posts/{id}/captions/{kopie kanálu}`; popisek tak vzniká jen jako verze. Ostatní pole PATCH a běžné
  kanály Brightbean (bez profilu JR) fungují beze změny. Testy: `test_content_api.py`.
## 2026-10-25 · F5-B08 — záložka Video

- `apps/jrc_video/templates/jrc_video/_upload_tab.html`, `static/jrc_video/video-tab.js` (nový), `upload.js`: záložka Video má
  přepínač zapnutých kanálů, výběr verze (poslední výchozí), vložený přehrávač FreeFrame (`/video/projects/<p>/assets/<a>?embed=1&version=<id>`)
  a odznak „Final for publishing“. Přihlášení jde skrytým formulářem POST na `/video-sso/` cíleným do iframe (stejná
  vstupenka a CSRF jako F5-B03, nikdo nic neklepe); bez synchronizovaného projektu a účtu místo přehrávače zpráva.
- `apps/jrc_video/models.py`, migrace `0005`: `VideoAsset.final_by`, `final_at` (kdo a kdy označil `final_version`).
- `apps/jrc_video/player.py` (nový), `upload_views.py`, `urls.py`: `POST .../video/versions/<id>/final/` označí (nebo zruší) finální verzi;
  smí jen člen s právem schvalovat, který není klient (owner, manager, vlastní role s `approve_posts`), jen hotová verze, jinak 403/409.
- `apps/jrc_video/uploads.py`, `tasks.py`, `apps.py`: stav převodu se obnovuje i bez karty nahrávání: při otevření záložky
  a opakovanou úlohou workeru `jrc_refresh_video_statuses` (každých 30 s, servisní účet `jrc-sync`).
- `apps/jrc_production/views.py`: záložka Video předává příznak `video_player_ready` a před zobrazením obnoví stav verzí.
- `apps/jrc_video/tests/test_player.py` (21 testů). Živé ověření: `make test-f5-b08-video` (`scripts/F5-B08/`).

## 2026-10-25 · F7-B02 — schválení klientem na detailu obsahu

- `apps/jrc_production/services.py`: nové `can_decide(post, membership)` je jediné pravidlo, kdo smí rozhodnout (schválit i
  požádat o změny): oprávnění `approve_posts` a obsah ve stavu `pending_review`/`pending_client`; v dvoustupňovém režimu
  (`required_internal_and_client`) tým rozhoduje při `pending_review`, klient až při `pending_client`. `available_moves()` ho
  používá pro přesun do Approved. Nová služba `request_content_changes()` (povinný komentář, zámek, kontrola očekávané fáze)
  volá `approvals.request_changes`; fáze zůstává Review, záznam historie a upozornění autorovi dělá Brightbean.
- `apps/jrc_production/approval.py` (nový): shrnutí pro kartu Approval (poslední uložená verze scénáře, popisky kanálů,
  finální verze videa nebo poslední hotová), stavová věta, poslední rozhodnutí podle viditelnosti poznámky, seznam „Waiting for you“.
- `apps/jrc_production/views.py`, `urls.py`: `POST .../content/<obsah>/approval/` (`decision=approve|request_changes`, komentář,
  `expected_stage`); schválení jde přes `move_content`. Nástěnka předává klientovi `waiting_for_you`.
- `templates/jrc_production/_approval_tab.html` (nový), `content_detail.html`, `board.html`: karta Approval s tlačítky
  Approve / Request changes a panel „Waiting for you“ na nástěnce (jen obsah klienta, kde je člen a kde je na řadě).
- Testy: `apps/jrc_production/tests/test_approval.py` (18).
- Živé ověření: `make test-f7-b02-approval` (`scripts/F7-B02/`), jen projekt `jrc-f7b02`; snímky `ops/screenshoty/F7-B02/`.
## 2026-10-25 · F9-B02 — MCP nástroje pro obsah

- `apps/mcp/handlers.py`: přidáno sedm nástrojů `jrc_get_script`, `jrc_save_script`, `jrc_get_caption`,
  `jrc_save_caption`, `jrc_list_comments`, `jrc_add_comment` a `jrc_get_stage`. Popisy a vstupní schémata
  vysvětlují verzování, viditelnost a potřebná oprávnění.
- Čtení a zápis používají stejné pomocné funkce a služby jako REST F9-B01: `jrc_texts.services`,
  `approvals.comments` a odpovědi z `apps/api/routers/content.py`. Zápis scénáře/popisku vždy vytvoří
  verzi přes `base_version`; komentáře filtruje služba podle role. Chyby MCP nesou původní HTTP status
  v `error.data.status`. Obsah mimo rozsah účtů klíče je 404.
- `apps/mcp/tests/test_content_tools.py`: katalog a všech sedm nástrojů, zápis a konflikt verzí, zákaz
  zápisu read-only klíčem, skrytí interních komentářů klientovi a obsah mimo rozsah klíče.
## 2026-10-25 · F7-B03 — upozornění v aplikaci

- `apps/notifications/audience.py` (nový): kdo je tým (ne `client`, ne `viewer`), kdo klientská strana, `content_path(post, tab)`
  (odkaz na detail obsahu a záložku) a `decides_at_step()` – pravidlo „kdo je na řadě“ shodné s `can_decide`
  (dvoustupňově nejdřív tým při `pending_review`, klient při `pending_client`).
- `apps/approvals/services.py`: `submit_for_review` a `resubmit_post` už neposílají „Post submitted“ každému s `approve_posts`
  (nález F7-B02), ale jen těm, kdo jsou na řadě; klient dostane `client_approval_requested`. Rozhodnutí klienta (schválení, žádost o změny)
  jde autorovi i celému týmu; žádost o pozastavení jen týmu. Všechna upozornění nesou `action_url` (záložka Approval).
  `apps/approvals/tasks.py`: připomínka týmu stejným pravidlem; `apps/approvals/comments.py`: odkaz na záložku Comments.
- `apps/jrc_production/notifications.py` (nový): upozornění na novou uloženou verzi scénáře/popisku (`jrc_texts.services.save`,
  scénář vytvořený rovnou s textem) a na hotový převod videa (`jrc_video.uploads._apply_remote`, jen přechod do `ready`, bez duplicit).
  Tým bez autora verze; klient a viewer jen od fáze Review. Texty nikdy necitují obsah ani poznámky. Chyba upozornění neruší uložení.
- `apps/notifications`: nové typy `content_script_version`, `content_caption_version`, `content_video_version` (migrace 0006);
  `client_approval_requested` je nově i v aplikaci (dřív jen e-mail); e-mail dostává absolutní odkaz (`action_link`), seznam upozornění
  odkazuje na detail obsahu. `NOTIFICATION_WEBHOOKS_ENABLED=False` v `config/settings/jrc.py` vypíná kanál webhook (e-mail zůstává konzole).
- Testy: `apps/jrc_production/tests/test_notifications.py` (50).
- Opravy po review (F7-B03): `engine._dispatch` a `_dispatch_webhook` kontrolují `NOTIFICATION_WEBHOOKS_ENABLED` i při odeslání, čekající a opakovaná
  webhook doručení se při vypnutí uzavřou jako `failed` bez spojení; odkazy v seznamu, zásuvce i e-mailu jdou přes `Notification.safe_action_url`
  (jen cesta aplikace s jedním `/`); `_notify_clients` posílá jen aktivním klientům, kteří rozhodují v kroku `pending_client`;
  `_decision_recipients` bere autora jen s aktivním členstvím v klientovi. Testy: 15 nových v `test_notifications.py`.
# 2026-10-26 · P1-B02 — zdrojový kód, pozvánky, SMTP a publikace klientem

- Build Brightbean vytváří `git archive` celého repozitáře do `tar.gz` s revizí v názvu; archiv je uložený v obrazu mimo zdrojový bind mount a neobsahuje ignorované `.env`, zálohy ani logy. Přihlášený uživatel ho stáhne přes About & license a odkaz v patičce.
- Čekající pozvánky i nově odeslané a znovu odeslané pozvánky zobrazují „Copy link“. Odkaz se skládá z `APP_URL` a pojmenované URL aplikace, takže zachovává veřejný původ a `JRC_BASE_PATH`; řádek je viditelný jen správcům organizace.
- `JRC_SMTP_HOST`, `JRC_SMTP_PORT`, `JRC_SMTP_USER`, `JRC_SMTP_PASSWORD`, `JRC_SMTP_FROM` zapínají SMTP. Port 465 používá TLS, ostatní porty STARTTLS; bez úplné konfigurace aplikace zůstává na konzolovém backendu. Heslo se nepíše do logu.
- Produkční cíle sestavení odmítnou nečistý worktree; Brightbean archiv i oba obrazy se sestavují ze stejné revize. Pro SMTP má přístup ven pouze volitelný relay s pevným cílem `JRC_SMTP_HOST:JRC_SMTP_PORT`; ostatní služby zůstávají bez internetu. Lokální test používá izolovaný SMTP kontejner.
- Po review: SMTP výjimky nezobrazují přihlašovací údaje, stažení videa ověřuje schválení, popisek a stav finální verze, pozvánky fungují i v HTMX odpovědích a odkazy i skryté odpovědi respektují veřejnou předponu a hranice workspace. Přidány regresní testy pro všech sedm nálezů.
- Role `client` může na kartě Publish stáhnout hotové finální video, kopírovat popisek a zaznamenat ruční publikaci schváleného příspěvku s popiskem a případným hotovým videem. Role `viewer` zůstává bez těchto oprávnění.
- Přidány regrese pro archiv a přihlášení, odkazy pozvánek, klientská oprávnění i SMTP nastavení.

## 2026-11-04 · P1-B08 — záložka Concept (rozpracování nápadu ve verzích)

- `jrc_texts`: nový druh `TextDocument.Kind.CONCEPT` (migrace `0004_concept`: jeden koncept na obsah, nikdy na kopii kanálu).
  Verzování, průběžné ukládání, neměnné uložené verze, porovnání a souběh 409 sdílí se scénářem (`views._text_editor`).
- Adresy `…/content/<id>/concept/` (editor) a `…/concept/to-script/` (POST „Use as script draft“: poslední uložený koncept
  jako nová verze scénáře; služba `copy_concept_to_script`, nikdy přes otevřený koncept scénáře jiného člověka).
- Detail obsahu: záložky `concept, script, video, caption, approval, comments, publish, history`; bez `?tab=` se otevře
  Concept, dokud scénář nemá uloženou verzi s textem. Šablona `jrc_texts/script.html` slouží oběma záložkám
  (`text_kind`); `editor/script.mjs` bere názvy textu z `data-noun`/`data-empty` (projeví se po `make build-bb`).
- REST `GET/POST /api/v1/posts/{id}/concept` (stejné schéma jako `/script`, audit `concept.write`), MCP `jrc_get_concept`,
  `jrc_save_concept`. Upozornění: typ `content_script_version`, nadpis „New concept version“, odkaz `?tab=concept`.

## 2026-11-04 · P1-B10 — náhledový obrázek každého kanálu

- Nová aplikace `jrc_thumbnails` a migrace `0001_initial`: `ChannelThumbnail` uchovává obrázky jednotlivých
  kanálových kopií jako číslované verze, aktuální je poslední; historie zůstává celá dostupná.
- Nahrání v Caption a Publish (na telefonu `accept="image/*"`); neuložené popisky při nahrání chrání kontrola před obnovením stránky.
  Tým owner/manager/editor a contributor
  u vlastního obsahu, s kontrolou oprávnění k úpravě textů. Klient a viewer nenahrávají ani přes vlastní roli.
- Server ověřuje JPG/PNG/WebP pomocí Pillow včetně načtení obrazových dat, velikost do 20 MiB a počet pixelů.
  Soukromé soubory v `jrc-app` čte brána P1-B03 pouze s platným členstvím ve workspace; cizí workspace vrací 404.
- „Download thumbnail“ i stažení finálního videa používají společnou kontrolu `jrc_video.downloads`:
  publikační oprávnění (včetně klienta), nearchivovaný workspace, schválený, naplánovaný či publikovaný kanál,
  neprázdný uložený popisek a připravený finál. Stejné podmínky platí pro endpointy a odkazy
  v Caption i Publish, včetně historie náhledů. Approval zobrazuje aktuální náhled kanálu.
  Kanál s historií náhledů nelze odebrat; smazání celého obsahu zůstává možné.
- Regresní testy `apps/jrc_thumbnails/tests/` a lokální průchod Chromium `scripts/P1-B10/run.sh`
  (owner/klient, 1440/390 px, skutečné soubory přes S3, historie a porovnání stažených dat).

## 2026-11-04 · P1-B11 — bez obrazovky souhlasu Brightbean („Almost there“)

- `jrc_ui`: nový vypínač funkce `terms` (cesta `/accounts/accept-terms/`), v `MVP_FEATURES` vypnutý → stránka souhlasu vrací 404.
  `configure_ui` nahrazuje upstream `TosAcceptanceMiddleware` obalem `jrc_ui.middleware.TermsAcceptanceMiddleware`, který
  přesměrování na souhlas provede jen při zapnuté funkci; noví uživatelé (pozvánka, `createsuperuser`) jdou rovnou do aplikace.
  `tos_accepted_at` se nemění (vratné: `JRC_FEATURES["terms"] = True` vrátí upstream chování; regresní sada `jrc_test` ho dál ověřuje).
- `templates/account/signup.html`: odstavec s odkazy na brightbean.xyz Terms of Service / Privacy Policy jen při zapnuté funkci `terms`.
  About & license beze změny.
- Test: `apps/jrc_ui/tests/test_terms.py` (přihlášení nového uživatele, registrace přes pozvánku, 404 stránky souhlasu,
  vratnost, statická kontrola šablon s brightbean.xyz – zbylé jsou jen za vypnutými funkcemi `terms`, `reviews`, `intelligence`).

## 2026-11-05 · P1-B22 — SMTP přes relay s ověřením TLS

- `apps.common.smtp.RelayEmailBackend`: síťové spojení míří na `JRC_SMTP_RELAY_HOST`, ale TLS SNI a ověření certifikátu
  používá skutečný `EMAIL_HOST`. Funguje pro implicitní SSL/465 i STARTTLS/587; kontrola certifikátu zůstává zapnutá.
- Compose předává původní `JRC_SMTP_HOST` a samostatnou adresu relay; provozní nastavení volí nový backend a časový limit 20 s.
- `BudgetedEmailBackend` hlásí pevně danou kategorii chyby a číselný SMTP/TLS kód. Nepropouští text odpovědi serveru,
  adresy ani přihlašovací údaje do výjimky či logu.
- `make test-smtp-tls` ověřuje oba režimy přes skutečný relay s lokálním certifikátem a autentizací; zahrnuto v `make test`.


## 2026-11-06 · P1-B25 — společná kontrola zápisů a dokončení revize

- `jrc_ui.write_access`: registr webových zápisů odmítá neznámé cesty a kontroluje práva, aktivní členství,
  workspace a autorství. Servisní cesty již kontrolu členství nepřeskakují; nástěnka ověřuje cíl z formuláře.
- `composer.views`: společná autorizace zamčeného cíle pro uložení i autosave z URL/formuláře; ochrana
  publikovaných dat a nové schválení po změně se uplatní v obou případech. Neplatný cíl končí 404,
  účty připojované autosave jsou omezené na cílový workspace. Schvalovací přechody chipů používají služby approvals.
- `members.permissions`, `approvals`, `jrc_production`, `notifications`: společné pravidlo fáze a režimu
  schvalování (klient jen po týmu, viewer nikdy), atomické hromadné rozhodnutí, společná pravidla komentování
  a moderace. Viewer je jen pro čtení; klient nesmaže cizí komentář. Stejná pravidla řídí formuláře.
- Testy registru zahrnují všechny webové cesty i klasifikaci čtecích MCP nástrojů; nezávislé regresní případy
  pokrývají skutečné cíle, fáze, komentáře, servisní vstupy a odmítnutí bez změny dat. Docker spouštěče
  v `scripts/P1-B25/` omezují testy i Chromium na 3 GiB, Node 2048 MiB a běh kratší než 10 minut.
- Dokončení (Claude Opus): hromadné rozhodnutí autorizuje všechny vybrané obsahy před prvním přechodem
  (žádné upozornění o vrácené změně); tým v jednostupňovém režimu rozhodne i kopie zbylé v `pending_client`.
  Brána: anonymní zápis přesměruje na přihlášení jako `login_required` (kromě tokenů připojení), workspace
  z těla formuláře bez členství je 404, archivovaný workspace 403 (jako RBAC), komentářové zápisy jedním
  příznakem `comment`. Testy upozornění o rozhodnutí klienta vedou obsah do klientské fáze dvoustupňového režimu.
## 2026-11-06 · P1-B23 — Organizace a oprávnění nastavení

- Osobní organizace/workspace vznikají jen při samostatné otevřené registraci. Vytvoření účtu přes ORM a přijetí pozvánky
  je nezakládá; přijetí pozvánky nemaže členství v jiných organizacích. Samostatný demo účet se připravuje výslovně.
- RBAC vybírá organizaci podle otevřeného workspace nebo ověřené volby v relaci. Menu nabízí přepínač pro více organizací;
  seznamy workspaců, osobní profil i organizační stránky používají stejný kontext. Oprávnění vlastníka jiné organizace se nepřenáší.
- Členové, organizační nastavení a seznam správy workspaců vyžadují org owner/admin. Nastavení workspace, schvalování a profil
  klienta vyžadují workspace owner/manager na GET i POST; role manager má odpovídající oprávnění v registru.
- Smazání jedné organizace zachová účet a členství v ostatních, nepřipravuje nové osobní organizace.
- `manage.py jrc_repair_organizations` standardně jen vypíše kandidáty. `--apply --backup-file <nový privátní soubor>`
  doplní chybějící běžná členství a smaže jen nedotčené prázdné osobní organizace; `--restore <soubor>` změny vrátí.
  Příkaz se nespouští automaticky při migraci ani při požadavku webu. Produkční použití je až po záloze a kontrole výpisu.
- Zápis na adrese bez workspace/organizace v URL (organizační nastavení, nový workspace, tým a pozvánky, API klíče, sdílená
  knihovna médií) míří na organizaci, kterou ukazovala odeslaná stránka: formuláře posílají `organization_id`, htmx/fetch
  hlavičku `X-JRC-Organization-Id` (z `data-jrc-organization-id` v `base.html`). `RBACMiddleware` cíl ověří proti členství
  a role se kontroluje vůči němu; `require_org_role` a správa API klíčů zápis bez uvedeného cíle odmítnou (403). Volba
  organizace v relaci, sdílená všemi kartami, slouží jen k zobrazení. Aktivní organizaci mění jen skutečně úspěšná akce:
  zobrazená stránka workspace (GET 2xx, ne htmx/XHR) nebo zápis, který pohled výslovně potvrdí `activate_organization`;
  chybný formulář nastavení organizace se znovu zobrazí (400) pro tutéž organizaci.
- Jednorázové zobrazení API tokenu nese ID klíče a organizace; ukáže se jen na seznamu té organizace při platném klíči
  a oprávnění `manage_api_keys`, jinak se zahodí (nejpozději po 10 minutách).
- Výběr účtů po OAuth (`social_accounts:select_account`) je svázaný s ID toku (`?flow=` a skryté pole); každý tok má
  vlastní záznam v relaci a před zápisem se znovu ověří přístup k workspace.
- Zpětné volání OAuth sociálních sítí bere organizaci z workspace v podepsaném stavu, ne z relace.

### P2-B04 — úpravy detailu obsahu

- Název se upravuje přímo kliknutím v hlavičce (Enter nebo opuštění pole uloží, Escape zruší); používá stávající
  službu přejmenování včetně návratu ke schválení. Kategorie workspace a navržené datum se ukládají bez načtení stránky.
- Navržené datum respektuje časové pásmo workspace, lze ho vymazat a nejde jím přepsat skutečný publikační plán.
  Změny kategorií a navržených dat mají vlastní záznam v History.
- Uložené verze konceptu, scriptu a popisků mají volitelný upravitelný název s historií. Metadata žijí v samostatné
  tabulce; databázová ochrana uloženého textu, autora a času uložení zůstává. Popisky zobrazují autora a čas všech verzí.
- Copy kopíruje právě zobrazený text (i rozepsaný), popisek nebo řádky shotlistu. Záložka Caption už nemá Instagram
  preview, počítadlo znaků zůstává. Comments se v detailu jmenuje Discussion; staré odkazy se dál otevřou.
- Migrace: `jrc_production.0006`, `jrc_production.0007`, `jrc_texts.0005`. Při nasazení znovu sestavit editor z
  `apps/jrc_texts/editor/script.mjs` a shromáždit statické soubory. Ověřovací skripty: `scripts/P2-B04/` v kořeni repozitáře.
## 2026-11-14 — P2-B10

- Video verze tvoří jeden sloupec rozbalovacích řádků; poslední verze se otevře automaticky. Přehrávač se načte jen pro otevřenou verzi aktivního kanálu; zavření a změna kanálu zastaví přehrávání. Obnova stavů zachová otevřený řádek i přehrávač.
- Každá `VideoVersion` má soukromý SRT přepis (migrace `jrc_video.0008`): nahrání/náhrada/smazání podle `can_upload`, čtení podle členství umožňujícího zobrazit verzi. Limit 1 MiB, UTF-8 a kontrola struktury/časů. Náhled je prostý text; titulky se do přehrávače nevkládají. Staré objekty se mažou po potvrzení transakce i při odstranění obsahu.
- Parser přijímá i více prázdných řádků mezi titulky; prázdný blok nezpůsobí chybu serveru. Regresní ověření zachovává původní bajty souboru i text náhledu.
- Ověření: `apps/jrc_video/tests/test_transcripts.py` a `scripts/P2-B10/`; při nasazení migrace a collectstatic, bez změn FreeFrame/editoru a jejich sestavení.

## 2026-11-13 — P2-B02

- Odhlášení před ukončením relace serverově volá FreeFrame `/auth/jrc-logout` jménem řízeného uživatele. Zneplatní jeho dosavadní video tokeny včetně HttpOnly přenosu HLS a smaže FF přihlašovací cookies. Při nedostupném FF ponechá přihlášení, vrátí 503 a nabídne opakování; účet bez videa další službu nepotřebuje.
- Testy pokrývají CSRF, zneplatnění před odhlášením, výpadek s opakováním a účet bez videa. Živé průchody obou aplikací jsou v `scripts/P2-B02/`.

### P2-B14 — výstupy (kanál + formát), shotlist a script po formátech

- `PlatformPost.output_format` (`apps/composer/output_formats.py`): obecný formát `long_form`, `short_form`, `story`, `post`;
  každá platforma má vlastní název (YouTube · Video / Shorts, Instagram · Reel / Story / Post). Unikátnost
  `(post, social_account)` nahradila `(post, social_account, output_format)`, takže jeden kanál může mít v příspěvku víc
  výstupů. Prázdný formát doplní pole při `save()` i `bulk_create()` výchozím formátem platformy (duplikát, opakování,
  převod nápadu, API).
- Migrace `composer.0025`: každá stávající kopie = výstup s výchozím formátem, nebo s formátem podle dosavadního
  `platform_extra["post_type"]` (short/reel → short form, story → story…). Žádný řádek nevzniká ani nezaniká.
  Zpětná migrace se odmítne hned prvním krokem (před odstraněním čehokoliv), pokud by ztratila data: dva výstupy
  jednoho obsahu na kanálu, formát neodvoditelný z `post_type`, položka shotlistu mimo první seznam. `jrc_production.0009`: položky shotlistu
  dostanou formát (stávající seznam = první formát obsahu).
- Publisher: formát výstupu je nápověda typu (`_resolve_post_type`, krok 1b) po výslovném `post_type`; kontrola médií platí stejně.
- Starý editor a CSV import (`account_copy`) pracují s prvním výstupem kanálu místo `get_or_create`; mazání `?account=`
  odebere všechny výstupy kanálu. API: `output_format`/`output_label` v `PlatformPostSummary`, `output_format` v přidání
  kanálu, popiscích a shotlistu.
- Detail, kalendář, fronta, schvalování, klientský portál, upozornění a názvy souborů náhledů ukazují výstup
  („YouTube · Shorts · kanál“). Nástěnka ukazuje příspěvek jako celek (kanál jednou, se seznamem formátů).
- Shotlist má podzáložky po formátech (`?format=`), script nabízí oddíl (nadpis) pro každý formát. Při nasazení znovu
  sestavit editor z `apps/jrc_texts/editor/script.mjs` a shromáždit statické soubory. Živý průchod: `scripts/P2-B14/`.
- Oprava po review: schválení posuzuje každý výstup, který akce starého editoru přesune (`_validate_approval_release`);
  fronty slotů (`calendar.services`) odmítají operace nad obsahem s více výstupy na kanálu fronty (`AmbiguousOutputError`),
  druhý výstup nejde přidat kanálu, na kterém je obsah ve frontě, a výstup maže/posouvá jen svou položku fronty
  (`queue_entries_of`: publisher, vrácení do draftu, vrácení ke schválení, kalendář). Nápověda typu z formátu jen pro typy
  v `provider.supported_post_types` (Facebook Story jde podle médií, ne jako text).

## 2026-11-14 — P2-B15 (duplikát videa pro další výstup)

- Záložka Video: u hotové verze akce „Use for another output…“ (jen kdo smí nahrát verzi, obsah s více výstupy). Dialog
  nabídne ostatní výstupy obsahu a povinnou otázku „Keep comments?“. `jrc_video/reuse.py` volá jménem uživatele
  FreeFrame `POST /jrc/versions/{id}/duplicate`; cílový výstup dostane hotovou verzi se stejným souborem (bez nahrání a
  převodu). Koncový bod `versions/<id>/duplicate/` je v bráně zápisů (`jrc_ui/write_access.py`).
- `VideoVersion.copied_from`, `copied_from_label`, `comments_copied` (migrace `jrc_video.0009`); řádek verze ukazuje
  „Same file as v2 · YouTube · Video · … · comments kept“. History: „Used video v2 · … for YouTube · Shorts · … as v1 ·
  comments kept / without comments“; upozornění o nové verzi říká, odkud video je. Schvalování podle `approvals.edits`
  (rozhoduje finální verze). Testy `apps/jrc_video/tests/test_reuse.py`, živý průchod `scripts/P2-B15/`.


### P2-B26 — formáty kanálu a koš výstupů (25. 11. 2026)

- `ChannelProfile.output_formats` (migrace `jrc_channels.0005`): uspořádaný seznam `{format, allows_images}`, první je výchozí. Počáteční hodnoty zachovávají `PLATFORM_FORMATS`; Post/Story povolují obrázky. Nastavení dovolí přidat, odebrat, přesunout, zvolit výchozí a změnit obrázky; poslední formát nelze odebrat. Odebrané používané formáty zůstávají na výstupech a mají upozornění s počtem. Společné funkce `channel_formats`, `channel_default`, `channel_allows_images` v `composer/output_formats.py` jsou vstup pro další bloky (B28). UI detailu, nové tvorby včetně kalendáře a API používají kanál; API `/accounts` vrací i jeho formáty.
- `PlatformPost.trashed_at` (migrace `composer.0026`): aktivní správce vynechá výstupy v koši. Kalendář a křížek detailu přesunou jen vybraný výstup; rodič i poslední příspěvek bez kanálu zůstávají. Zachová se popisek, video, thumbnail i datum, ruší se fronta a automatická publikace; obnova nezapíná zrušené odeslání. Opakované pokusy publisheru znovu ověřují aktivní výstup pod zámkem.
- `jrc_production/trash_views.py`: jeden koš klienta, typy Content/Output a filtr příspěvku/typu. Typový registr `TRASH_TYPES` umožňuje B24 připojit Version (název, načtení řádků, služba obnovy/mazání). Detail používá HTMX a nativní dialog, obnova aktualizuje štítky i aktuální záložku bez navigace. Registrace nových zápisů v `jrc_ui/write_access.py`. Zpětné migrace odmítnou zahodit vlastní nastavení nebo výstupy v koši; standardní přechod zpět a znovu vpřed zachová data.
- Regrese `jrc_production/tests/test_channel_formats_trash.py`, aktualizovaná očekávání kalendáře/odebírání. Živě ověřeno v Chromiu (jen vlastní projekt, vymyšlená data), snímky `ops/screenshoty/kolo2/P2-B26/`.

- Opravy po review: koš se vynechává i ve schvalovacích připomínkách, hromadných rozhodnutích, klientském portálu a přehledu videí. Publikované a právě publikované výstupy nelze přesunout do koše žádnou cestou. Fronta zůstává, má-li účet další aktivní výstup. Koš detailu nese klienta v adrese i při filtrování a akcích; neplatné uložené formáty se přeskočí a prázdné nastavení použije výchozí hodnoty platformy.
