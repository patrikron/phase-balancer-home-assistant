# Fasbalanserare för Home Assistant

En custom integration som håller varje fas under huvudsäkringen och delar ut den ström som finns kvar till husets styrbara laster efter prioritet: laddbox, batteri, element, värmepump och relälaster.

> **Skuggläge som standard.** Balanseraren räknar och visar vad den skulle ha gjort. Från 0.2 kan styrning slås på per enhet med enhetens brytare **Styrning**; är den av skrivs ingenting till enheten.

## Så fungerar det

Balanseraren läser strömmen per fas (till exempel från Tibber Pulse) några gånger i minuten och räknar ut hur mycket som finns kvar under säkringen. Varje styrbar enhet läggs till med sina faser, sin effekt och en prioritet. Det enheten drar just nu räknas tillbaka, så att den inte trängs undan av sin egen last.

Utrymmet delas ut i ordning:

1. **Klass:** måste, planerad, komfort, överskott. En planerare kan ange klassen i sin begäran, annars gäller enhetens standardklass.
2. **Prioritet 1–10** inom klassen (10 vinner).
3. En enhet tar bara utrymme på sina egna faser. Ett element på L1 påverkas alltså inte av att L2 är full.
4. Element och relälaster är antingen på eller av. En laddbox får 0 hellre än mindre än sin lägsta effekt.

Gränsen sänks direkt när en fas går över själva säkringen, och efter en stund (standard 45 s) när den bara ligger över målet (säkring minus marginal). Den höjs igen först när utrymmet har funnits en stund (standard 180 s). Är fasmätningen äldre än 60 s används reservmätningen, om den finns. Annars går balanseraren till `failsafe`.

### Reservmätning (0.6.0)

Fyll i **Husets totala näteffekt** (W eller kW, till exempel från växelriktarens elmätare) så fortsätter skyddet när fassensorerna tystnar. Balanseraren utgår då från hur lasten låg på faserna precis innan, lägger till det enheterna drar nu och räknar en ökning av den okända lasten på alla tre faserna, eftersom totalen inte visar vilken fas den ligger på. Uppskattningen är alltså försiktig och kan begränsa mer än nödvändigt. En ökning räknas när den har varat i 30 s. Har fassensorerna varit tysta i mer än 30 minuter, eller aldrig svarat, antas den tyngsta fasen ha minst 1,3 gånger medelströmmen. Är även näteffekten tyst blir det `failsafe`. Statusattributet `matning` är `fas`, `nat` eller `ingen`, och kortet visar när reserven används.

## Installation

Kopiera `custom_components/phase_balancer` till `/config/custom_components/`, starta om Home Assistant och lägg till **Fasbalanserare** under Inställningar → Enheter och tjänster. Kräver Home Assistant 2025.5 eller senare (underposter).

1. Fyll i säkring, marginal och de tre fassensorerna.
2. Lägg till varje styrbar enhet med **Lägg till enhet** på integrationens sida: typ, faser, effektsensor, högsta och lägsta effekt, prioritet och klass.

Kortet `custom:phase-balancer-card` laddas automatiskt och visar en stapel per fas: okontrollerad last (grå), varje enhet i sin färg och det som är kvar (streckat), med målet och säkringen som linjer. Under staplarna listas enheterna i den ordning de får utrymme (klass, sedan prioritet), med fas, klass, prio och om de styrs. `show_order: false` döljer ordningen.

## Entiteter

| Entitet | Innehåll |
|---|---|
| `sensor.fasbalanserare_kvar_l1` / `_l2` / `_l3` | Ampere kvar per fas efter all tilldelning |
| `sensor.fasbalanserare_kvar_effekt` | kW som ryms för en symmetrisk trefaslast (fullaste fasen avgör) |
| `sensor.fasbalanserare_status` | `ok`, `begransar`, `failsafe` eller `startar`; attribut med faser, enheter och dagens statistik |
| `sensor.<enhet>_tilldelad` | Gränsen för enheten i kW (det som skulle skrivas i styrläget) |
| `binary_sensor.<enhet>_begransad` | På när enheten får mindre än den bad om |
| `switch.<enhet>_styrning` | Styrning på/av för enheten (av = skuggläge); attribut `atgard` och `aterstalls_till` |

## Styrning (0.2)

Varje enhet med en styrentitet får en brytare `switch.<enhet>_styrning`, av som standard. När den är på skriver balanseraren till styrentiteten:

| Styrentitet | Vid begränsning | När gränsen släpper |
|---|---|---|
| `number` (t.ex. laddboxens ström i A) | Sätts till de ampere gränsen tillåter, aldrig över värdet den hade när styrningen började och aldrig under entitetens `min` | Tillbaka till det sparade värdet |
| `climate` (element, värmepump) | Börvärdet sänks med **Sänk termostaten med** (standard 3 °C), eller termostaten stängs av (läge av) om **Stäng av termostaten i stället** är på | Tillbaka till det sparade börvärdet eller läget |
| `switch` | Stängs av när gränsen är 0 | Slås på igen, bara om balanseraren stängde av den |

- Ett värde som någon annan (du eller en automation) ändrar medan balanseraren håller enheten blir det nya värdet att återgå till. För termostater läggs sänkningen på det nya värdet.
- En enhet släpps när dess fas har plats för det den begär (0.5.1), inte först när det finns plats för dess högsta effekt. En laddbox släpps när det finns plats för det sparade strömvärdet; fram till dess följer strömmen gränsen.
- En laddbox som hålls på minst sin lägsta laddström men inte drar något (bilen är full eller urkopplad) begär ingen effekt (0.5.2). Den tar då ingen plats från andra enheter och släpps efter återhämtningstiden.
- En enhet som startar när fasen har plats begränsas inte av en låg gräns som är kvar från en tidigare topp (0.5.2).
- **Minsta tid på efter återställning** (standard 5 min för element, 10 min för värmepump och relälaster, 0 för laddbox): så länge rör balanseraren inte enheten igen, om inte en fas går över själva säkringen.
- Balanseraren skriver högst var 10:e sekund till samma entitet och väntar upp till 60 s på att enheten ska visa det skrivna värdet.
- Stängs brytaren av, går mätningen till `failsafe` eller laddas integrationen om, återställs enheten direkt. Sparade värden överlever en omstart.
- Balanseraren skriver aldrig själv till batteriet. Batteriplaneraren (0.19.0 eller senare) kan i stället följa batteriets tilldelning, se nedan.
- En laddbox kan inte stängas av med strömmen: lägsta värdet är entitetens `min` (6 A för de flesta).

## Begäran från en planerare

En planerare (till exempel en batteri- eller billaddningsplanerare) publicerar en sensor per last och väljs som **Begäran från planerare** på enheten:

- Tillstånd: önskad effekt i kW (eller W).
- Attribut: `min_kw` (lägsta meningsfulla effekt), `klass` (`maste`, `planerad`, `komfort`, `overskott`), `giltig_till` (ISO-tid, därefter räknas begäran som 0) och `skal` (visas i attributen).

Utan begäran-sensor räknas det enheten drar just nu som dess önskan (ett element på/av för sin fulla effekt).

Har begäran attributet `foljer_tilldelning: true` styr planeraren enheten efter balanserarens tilldelning. Enheten visas då som styrd, och som lastbalanserad medan den är begränsad.

## Batteriet via Batteriplaneraren

Bara en av dem ska begränsa batteriets laddning, annars kan de motarbeta varandra. Så här tar balanseraren över batteriets säkringsskydd:

1. Lägg till batteriet som enhet (typ batteri, alla tre faser) med batteriets effekt som effektsensor och `sensor.batteriplanerare_laddbegaran` som **Begäran från planerare**.
2. Välj i Batteriplaneraren **Säkringsskydd för laddtakten: Fasbalanseraren** och ange batteriets sensor `sensor.<batteri>_tilldelad`.

Batteriet får sedan sin plats i turordningen efter klass och prioritet, och planeraren skriver laddtakten efter tilldelningen. I `failsafe` är tilldelningen `unavailable`, och planeraren går då tillbaka till sitt eget skydd.

## Kända begränsningar

- `select`-entiteter styrs inte. Batteriet styrs bara via Batteriplaneraren. Sköter dess eget säkringsskydd batteriet står det "sänks av batteriplaneraren" i loggen (0.6.1).
- Fasströmmen tolkas som belopp. Vid export (solceller) räknas strömmen alltså som last, vilket är på den säkra sidan men begränsar mer än nödvändigt.
- Reservmätningen har bara husets totala effekt, inte effekten per fas. Flyttas last mellan faserna utan att totalen ändras märks det först efter 30 minuter.

## Utveckling

```bash
pip install pytest-homeassistant-custom-component==0.13.316   # HA 2026.2
python -m pytest -q tests
```
