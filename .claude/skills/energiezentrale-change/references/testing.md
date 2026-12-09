# Tests

## Was getestet wird
- **Fachlich:** was eine Installation erlebt: gesendete Gerätebefehle, Ladeentscheidungen,
  Hinweise, Logeinträge, an EOS übertragene Werte, gespeicherter Zustand, Berichte.
- **Technisch:** Verträge an Grenzen: HTTP/Modbus/OCPP gegen lokale Emulatoren, HA über die
  echte State-Machine, Plugin-Schnittstelle, Release-Werkzeuge gegen ein Fake-GitHub.
- Nicht an der Implementierung festmachen: keine Aufrufe privater Funktionen zählen, keine
  internen Zwischenwerte prüfen, keine Mocks der eigenen Logik. Ein Refactoring ohne
  Verhaltensänderung darf keinen Test brechen.
- Testnamen sind Aussagen über Verhalten: `test_stale_grid_power_never_starts_charging`.

## Pflichtfälle
- Jede Fehlerbehebung bekommt einen Regressionstest, der vorher fehlschlägt.
- Fehlerpfade je Grenze: nicht erreichbar, Zeitüberschreitung, abgelehnt, unvollständige oder
  ungültige Antwort, veraltete/fehlende Messwerte, beschädigte gespeicherte Daten, gleichzeitige
  Änderungen, Neustart mitten im Ablauf, Wiederherstellung und deren Logeintrag.
- Eingabevalidierung: jede Ablehnung mit Feld und Grund (`BackendError.reason/fields`).
- Sicherheitsgrenzen: dass etwas *nicht* gesendet/geloggt/gespeichert wird.

## Struktur
- `tests/energy/<paket>/` spiegelt `energy/<paket>/` (sdk, model, control, …, adapters, plugins);
  `tests/integration/`, `tests/tooling/` (inkl. Architekturregeln), `tests/js/`.
- Hilfen nur aus `tests/helpers/`; nie aus einer Testdatei importieren (ein importierter
  `TestCase` läuft sonst doppelt). Basisklassen ohne Tests (`ControllerCase`, `FleetCase`),
  gemeinsame Verträge als Mixin ohne `TestCase` (`VictronContract`).
- Gemeinsame Fixtures in `tests/conftest.py`; Pfade über `helpers.common.ROOT`/`FIXTURES`.
- HA-Grenze: von `helpers.homeassistant.HomeAssistantCase` erben; `poll()` statt
  `_async_update_data()`, `async_set_updated_data()` + `data` statt `_present()`, `settle()`
  statt interne Tasks abwarten. Panel-API über `WebSocketClient` (echter Dispatcher, Schema,
  Admin-Prüfung) und die Antwort prüfen, die der Browser bekommt.
- Fehlerantworten: `reason` und `fields` nur aus den Allow-Lists; eingereichte Werte erscheinen
  nie in der Antwort.
- Neue Fälle derselben Regel parametrisieren statt Testfunktionen kopieren; vor dem Ergänzen
  nach vorhandenen Tests derselben Regel suchen (`git grep -n "def test_.*<stichwort>" tests`).

## Laufzeit
- Keine echten Wartezeiten: Zeitlimits sind Modulkonstanten (`CONFIRM_S`, `REQUEST_TIMEOUT_S`,
  `COMMAND_TIMEOUT_S` …) und werden per `monkeypatch` verkürzt; Zeit als Parameter `now` übergeben.
- Tests sind unabhängig und parallel lauffähig (`-n auto`): keine globalen Zustände, eigene
  temporäre Verzeichnisse (`temporary_project_directory`), freie Ports über Port 0.
- Ein einzelner Test über ~1 s ist ein Befund; mit `--durations=15` prüfen.

## Frontend
- Vitest mit den echten Sprachpaketen und dem echten Backend-Vertrag (`tests/js/backend.cjs`);
  Berechnungen nicht im Frontend nachbauen, sondern das Backend-Ergebnis darstellen.
- Geänderte Specs gezielt laufen lassen: `npx vitest run src/views/__tests__/<Datei>.spec.ts`
  (unter Windows aus `C:\...`, nicht `c:\...`).

### Vitest-Laufzeit und das echte Backend (`tests/js/backend.cjs`)
- `backend()` startet pro neuer Eingabe einen Python-Prozess. Er darf nur den HA-freien Kern
  (`energy/`) laden: Das Skript registriert das Integrationspaket ohne dessen `__init__`, das
  Home Assistant importiert (sonst 9–20 s je Aufruf). Neue Operationen nur aus `energy/`
  importieren, nie aus `bridge/`, `coordinator` oder dem Paket selbst.
- Symptom eines Rückfalls: große View-Specs (`UsageView`, `OverviewView`, `SettingsView`,
  `StatusView`) scheitern mit `Test timed out in 30000ms`, auch einzeln und auf unverändertem
  HEAD. Nachweis 2026-12-09: Gesamtlauf danach 53 s statt > 5 min mit Zeitüberschreitungen.
  Prüfen mit `python -X importtime -c "import custom_components.eos_energiezentrale.energy.views.status"`.
- Das Prüfskript meldet `NOTE vitest`, wenn alle Fehler Zeitüberschreitungen sind; das bleibt
  ein Fehlschlag und ist zu klären, nicht zu übergehen. `testTimeout` in
  `frontend/vite.config.ts` nicht erhöhen und Tests nicht überspringen.
- Vergleich mit einem sauberen Stand: `git worktree add --detach <scratchpad>/wt HEAD`, dort
  `npm ci --ignore-scripts` und die Spec. Danach unter Windows `node_modules` mit
  `Remove-Item -LiteralPath "\\?\<Pfad>" -Recurse -Force` löschen (lange Pfade) und
  `git worktree prune`.
