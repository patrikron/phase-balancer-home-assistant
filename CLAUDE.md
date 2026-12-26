# Fasbalanserare – kontext för nya sessioner

Läs hela filen innan du ändrar något. Skriv bara teknisk information om koden här, aldrig personliga uppgifter, entitets-id från en verklig installation eller länkar till privata dokument.

## Komponenten

`phase_balancer` ("Fasbalanserare"), version **0.6.1**. Håller varje fas under huvudsäkringen och delar ut kvarvarande ström till styrbara enheter efter klass och prioritet. Reglerar i sekunder, till skillnad från planerare (t.ex. `battery_planner`) som planerar per timme mot elpriset. De pratar via entiteter: planeraren publicerar en begäran-sensor, balanseraren publicerar kvar per fas och tilldelning per enhet.

- **Skuggläge som standard:** inget skrivs till en enhet förrän dess `switch.<enhet>_styrning` är på (0.2). Batteriet skrivs aldrig härifrån; sedan 0.5.0 kan Batteriplaneraren (0.19.0, `fuse_guard` = `fasbalanserare`) skriva laddtakten efter batteriets `tilldelad`.

| Fil | Innehåll |
|---|---|
| `balancer.py` | Ren Python. `free_per_phase()` (säkring − marginal − okontrollerad last; enheternas egen ström räknas tillbaka), `allocate()` (klass, sedan prioritet 10→1, bara egna faser, 0 under min), `Balancer` (gräns per enhet: ner direkt mer än `overload_a` över säkringen (0.4, standard 2 A), efter `hold_s` över målet eller inom överlasten, upp efter `recover_s` och `min_interval_s`; dagsstatistik). |
| `hub.py` | Läser fassensorer (`last_reported` för färskhet), effektsensorer och begäran-sensorer; kör var 5:e s och vid ändring; `failsafe` när mätningen är äldre än `stale_s`. `held()` = styrningen håller enheten (`lastbalanserad` i status, `tilldelad` och `begransad`). `follows()` (0.5.0): begäran-sensorn har `foljer_tilldelning`, alltså styr planeraren enheten efter tilldelningen; `controlled()` ger `styrs`, `held()` är då sant medan enheten är begränsad och `note()` = "planeraren följer tilldelningen". Loggen (`log`, 50 poster, sparas i `Store` under `_logg`, attributet `logg` nyast först): varje skrivning till en styrd enhet och början/slut på begränsning för enheter som inte styrs. `planner_guards()` (0.6.1): Batteriplanerarens sensor "Laddgräns säkringsskydd" (hittas via entitetsregistret) har `skydd` = `eget`/`eget_reserv` och `lage` = `styr`, då står det "sänks av batteriplaneraren" i stället för "styrs inte" för batteriet. Bara text, `styrs` är oförändrat. |
| `reserve.py` | Ren Python (0.6.0). `ReserveMeter`: reserv när fassensorerna är tysta, ur fältet `grid_power` (total näteffekt). `learn()` sparar okänd last per fas och okänd effekt vid varje fasrapport (median av 9), `observe()` håller 30 s av okänd effekt (lägsta räknas, eftersom enheternas sensorer släpar efter nätet), `estimate()` = median per fas + enheternas nuvarande ström + ökningen av okänd effekt på alla faser. Efter 30 min utan fasmätning, eller utan prov, minst 1,3 × medelströmmen. Enheternas effekt med tecken (batteri som laddar ur är negativt). `hub._measure()` väljer källa: attributet `matning` = `fas`/`nat`/`ingen`; bara `ingen` ger failsafe. |
| `config_flow.py` | Huvudpost (säkring, marginal, L1–L3, tider) + options flow. Underposter av typen `device` (namn, typ, faser, effektsensor, styrentitet, begäran-sensor, max/min kW, prioritet, klass, minsta tid). |
| `control.py` | Ren beslutslogik per styrentitet (`Actuator.step()`/`release()`): number = ampere ur gränsen (tak = sparat värde, golv = entitetens `min`), climate = börvärde − `setback_c`, eller läge av (`climate_off`, 0.3) med tidigare `hvac_mode` som återställs, switch = av vid gräns 0. Går in vid `limited`, släpper när gränsen rymmer det enheten begär (`_need_kw()`, 0.5.1; number: det sparade strömvärdet, utan begäran: `max_kw`). Andras ändringar blir nytt sparat värde efter `SETTLE_S`. Efter återställning vilar enheten `min_on_s` (standard per typ i `KIND_DEFAULTS`), utom när en fas är över säkringen. Sparat/skrivet värde i `Store`. |
| `switch.py` | `Styrning` per enhet med styrbar entitet (RestoreEntity, av som standard). |
| `sensor.py`, `binary_sensor.py` | `kvar_l1..3`, `kvar_effekt`, `status` på huvudenheten; `tilldelad` och `begransad` per underpost (`config_subentry_id`). `tilldelad` är `unavailable` i failsafe (0.5.0), så att en planerare som följer den går tillbaka till sitt eget skydd. `begransad` är också på medan styrningen håller enheten, så att en planerare kan läsa den. |
| `www/phase-balancer-card.js` | `custom:phase-balancer-card`, staplar per fas från statusattributen och enhetslistan i turordning (`show_order`), märket "Lastbalanserad" och en hopfälld logg (`log_rows`, standard 10, 0 döljer). |

## Beslut

- Klasser i ordning: `maste`, `planerad`, `komfort`, `overskott`.
- Element och relälaster är på/av (`ON_OFF_KINDS`); laddbox har minsta effekt (6 A × faser).
- Utan begäran-sensor = enhetens nuvarande drag är dess önskan. Medan styrningen håller enheten (avstängd eller sänkt) begär den det den drog innan (`hub._wish`, 0.4.0), så den visas som begränsad och slås på igen först när faserna har plats. Undantag (0.5.2, `Actuator.idle_by_itself()`): en laddbox som hålls på en ström den kan ladda med men ändå drar 0 begär inget (bilen är full eller urkopplad).
- En gammal låg gräns får inte bromsa en enhet som inte hålls (0.5.2): `Balancer.update(held=...)` lyfter gränsen direkt till det enheten drar när det ryms. Enheter som hålls höjs fortfarande långsamt, eftersom deras effektsensor kan släpa efter.
- Hubben släpper (återställer) alla enheter vid failsafe, när brytaren slås av och vid unload.
- Planerat: riktig reservmätning per fas (t.ex. växelriktarens effekt per fas via Modbus), riktning (export) i fasmätningen.

## Utveckling och test

```bash
pip install pytest-homeassistant-custom-component==0.13.316   # HA 2026.2
python -m pytest -q tests     # från repots rot
```

- Höj versionen på tre ställen vid release: `const.py`, `manifest.json` och `CARD_VERSION` i kortet. `release.yml` skapar `vX.Y.Z` när `manifest.json` ändras på `main`.
- `http` och `frontend` är `after_dependencies`; kortet registreras bara om de finns.
