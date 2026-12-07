# CAPTRON SEH11 für Home Assistant

Der Connector verbindet einen CAPTRON SEH11 mit Home Assistant über MQTT. Der Hub zeigt Firmware, Verbindung und Anlernstatus. Ein SMC liefert ein Berührungsereignis und bietet Ringfarbe, Ringeffekt, Display, Berührungssperre und Adressanzeige.

## Über den Home-Assistant-Marketplace installieren

1. In Home Assistant **Einstellungen → Marketplace → Über Link hinzufügen** öffnen. `schwarz-christoph/seh_homeassistant_connector` eingeben und **CAPTRON SEH11** installieren. Falls Home Assistant nach dem Inhaltstyp fragt, **Integration** auswählen.
2. Unter **Einstellungen → Geräte & Dienste** die Integration **MQTT** mit dem Broker verbinden, auf dem der SEH11 angemeldet ist.
3. Unter **Integration hinzufügen** nach **CAPTRON SEH11** suchen. Device-ID und Produktsegment des Hubs genau wie im MQTT-Topic eingeben. Für die automatische Tastererkennung die IP-Adresse des **SEH11** eintragen. Das Feld für vorhandene SMC-Taster kann dann leer bleiben.
4. Unter **Einstellungen → Geräte & Dienste → CAPTRON SEH11** erscheinen der Hub und seine Taster. Wenn Home Assistant nach der Installation einen Neustart anbietet, diesen zuerst ausführen. Beim Update von einer älteren Version übernimmt die Integration die bisherigen Geräte- und Entitäts-IDs aus MQTT.

Die Integration nutzt Home Assistants MQTT-Verbindung. Für denselben Hub jeweils eine Instanz des Connectors betreiben.

## Vorhandene Taster automatisch erkennen

Bei einem bereits eingerichteten Hub unter **Einstellungen → Geräte & Dienste → CAPTRON SEH11** das Menü des Hub-Eintrags öffnen, **Neu konfigurieren** wählen und die IP-Adresse des SEH11 eintragen.

Der Connector liest die Statusregister des Hubs nach dessen MQTT-Verbindung und danach jede Minute über Modbus TCP auf Port 502. Jede dort bestätigte SMC-Adresse erscheint als eigenes Gerät unter **CAPTRON SEH11**. Die Adressen und Einstellungen werden gespeichert, sodass die Geräte auch nach einem Neustart verfügbar sind. Der Sensor **Tastererkennung** zeigt das Ergebnis an. Die Suche liest den zuletzt am Hub bekannten Tasterstatus. Taster, die darin noch fehlen, können über den Anlernmodus hinzugefügt werden.

Ringfarbe, Effekt, Display und Berührungssperre lassen sich je Gerät steuern. Unter **Konfiguration** legt **Drehung** die Ausrichtung des Tasters auf 0° oder 180° fest. **Adresse anzeigen** steht unter **Diagnose**. Diagonalpfeile benötigen laut CAPTRON mindestens SMC-Firmware V5.3.7. Die Suche behält die Adressen und die vorhandene Ring- und Displaykonfiguration bei. Bei der ersten Änderung per Home Assistant übernimmt der Connector die Steuerung dieses Tasters. Mit hinterlegter Hub-IP nutzt er Modbus für die Tasterbefehle und die Polling-Liste. Ohne Hub-IP sendet er diese Befehle über MQTT. Tastendrücke empfängt er in beiden Fällen über MQTT.

- **Taster aktiv** schaltet die Berührungserkennung, den Ring und das Display gemeinsam ein oder aus. Beim Einschalten erscheinen die gespeicherten Anzeigeeinstellungen wieder. Eine zuvor eingeschaltete **Berührungssperre** bleibt aktiv.
- **Nach Berührung zurücksetzen** leert das Display und schaltet Ring, Uhrzeitanzeige und **Taster aktiv** aus. Die Option ist standardmäßig aktiv. Für die nächste Berührung schaltest du **Taster aktiv** wieder ein. Bei ausgeschaltetem Auto-Reset akzeptiert die Integration nach einer Berührung erst wieder eine Eingabe, wenn du **Taster zurücksetzen** drückst. Der **Berührungsstatus** unter **Diagnose** zeigt, ob der Taster ausgeschaltet ist oder auf einen Reset wartet.
- **Uhrzeit anzeigen** verwendet das vierstellige Format `HHMM`, etwa `0704` für 7:04 Uhr. Die Anzeige wird minütlich aktualisiert. Nach dem Ausschalten erscheint wieder der gespeicherte Displaytext. Die Integration verwendet die Zeitzone von Home Assistant. Der eigenständige Dienst verwendet seine lokale Zeitzone, die sich über `TZ` in `.env` einstellen lässt.

<!-- ha-marketplace:exclude-start -->
## Als eigenständigen Dienst ausführen

1. In Home Assistant unter **Einstellungen → Geräte & Dienste** die Integration **MQTT** mit dem vorhandenen Broker verbinden. Der SEH11 muss beim selben Broker angemeldet sein. In der Beispielkonfiguration steht `10.20.0.15`. Verwende diese Adresse, wenn der Broker dort läuft.
2. Auf einem Rechner, der den Broker erreicht, das Repository öffnen und die Einstellungen kopieren.

   ```sh
   cp .env.example .env
   cp config.example.json config.json
   ```

3. In `.env` Broker-Adresse, Port und gegebenenfalls Broker-Zugangsdaten eintragen. In `config.json` die Device-ID des SEH11 eintragen. Sie steht auf dem Hub und muss einschließlich Groß-/Kleinschreibung mit dem CAPTRON-MQTT-Topic übereinstimmen. `product` ist das Produktsegment desselben Topics. Bei Bedarf zeigt die MQTT-Integration unter **Auf ein Topic hören** mit `captron.com/+/nd/+/Pub/#` die Topics eines bereits verbundenen Hubs.
4. Für die automatische Erkennung `modbus_host` auf die IP-Adresse des SEH11 setzen. Bereits bekannte SMC-Adressen können unter `buttons` mit einem Namen eingetragen werden, beispielsweise `"buttons": {"1000": "Flur", "1001": "Küche"}`.
5. Den Connector starten.

   ```sh
   docker compose up -d --build
   docker compose logs -f connector
   ```

   Mit Python 3.10+ ist alternativ ein Start ohne Docker möglich.

   ```sh
   python3 -m venv .venv
   . .venv/bin/activate
   pip install -r requirements.txt
   set -a
   . ./.env
   set +a
   python main.py
   ```

6. In Home Assistant unter **Einstellungen → Geräte & Dienste → MQTT → Geräte** den Hub öffnen. Sobald seine Verbindung aktiv ist, einen vorhandenen Taster berühren und das Ereignis unter **Berührung** prüfen. Bei aktivem Auto-Reset vor der nächsten Berührung **Taster aktiv** wieder einschalten. Das Ereignis lässt sich als Auslöser für Automationen verwenden.

Bei einem abweichenden Discovery-Präfix kann `HA_DISCOVERY_PREFIX` in `.env` gesetzt werden. Für TLS `MQTT_TLS=true` und den passenden Broker-Port setzen. Bei einer privaten CA zeigt `MQTT_CA_CERT` auf die CA-Datei. Im Docker-Betrieb muss diese Datei zusätzlich in den Container eingebunden sein.
<!-- ha-marketplace:exclude-end -->

## Neue Taster anlernen

1. Auf dem Hub-Gerät in HA **Anlernen starten** drücken. Der Connector reserviert die nächste fortlaufende hexadezimale Adresse ab `1000` und signalisiert das Anlernen mit einem cyanfarbenen Ring.
2. Den neuen physischen Taster berühren. CAPTRON adressiert den Anlernbefehl an alle angeschlossenen SMCs. Währenddessen nur den vorgesehenen Taster berühren.
3. In HA **Testdruck vorbereiten** drücken und den neuen Taster erneut berühren. Eine MQTT-Meldung von der reservierten Adresse bestätigt die Zuordnung. Der Taster erscheint anschließend als eigenständiges HA-Gerät.

Der Anlernstatus zeigt die reservierte Adresse. Jede Phase wartet bis zu 90 Sekunden. Nach einem Timeout oder Neustart bleibt die Adresse reserviert. Wenn der Taster bereits adressiert wurde, mit **Testdruck vorbereiten** fortfahren. Andernfalls mit **Anlernen starten** dieselbe Adresse erneut anbieten. Das SDK beschreibt keinen Abbruchbefehl für eine ausstehende Hardware-Adressvergabe. Solange eine Adresse reserviert ist, verarbeitet der Connector ausschließlich den Testdruck für die Registrierung und pausiert die regulären HA-Tasterereignisse. Beim ersten Anlernversuch empfiehlt sich ein einzeln angeschlossener Testtaster, bis das Verhalten der vorhandenen Firmware bekannt ist.

Die Marketplace-Integration speichert Tasterzuordnungen und Einstellungen im Konfigurationsverzeichnis von Home Assistant. Beim eigenständigen Dienst liegen sie in `data/state.json`. Das eingebundene Datenverzeichnis bleibt bei einem Container-Neustart erhalten.

## Funktionsumfang und Prüfung

- Der Hub meldet eine reguläre Berührung mit `POST_PRESSED_STATE`. Das automatische und manuelle Zurücksetzen verwenden `PRE_PRESSED_STATE`.
- Mit Modbus-Polling kann der Hub alle erkannten Adressen abfragen, soweit das Modell sie unterstützt. Bei reinem MQTT-Polling stehen Tastendruck-Ereignisse für die ersten sechs Adressen in aufsteigender Reihenfolge zur Verfügung.
- Die Ringfarbe ist eine Auswahl aus sieben Farben und **Aus**. Ring und Display zeigen in HA die vom Connector gespeicherten Sollwerte, da das SDK für diese Befehle keinen bestätigten Istwert beschreibt. Ein leeres Displayfeld löscht die Anzeige. Eine Zahl zwischen 1 und 9999 wird zentriert. Texte mit fünf bis 64 darstellbaren 7-Segment-Zeichen laufen automatisch in Vier-Zeichen-Ausschnitten durch. Die Uhrzeit oder **Taster aktiv** auf **Aus** pausiert den Text. Ein Reset löscht ihn.
- Der Hub wird über `Get/MAM` geprüft. Nach einer erkannten Wiederverbindung sendet der Connector die gespeicherten Einstellungen und das Polling erneut. Der erste Betrieb setzt daher eine Firmware voraus, die auf `Get/MAM` mit Geräteinformationen antwortet.
- Erste Version für SMC-Taster. Externe LED-Streifen und Langdruck benötigen eigene Hardware-Validierung.

```sh
python -m unittest discover -s tests -v
```

Zusätzlich kann der MQTT-Ablauf gegen einen **separaten Testbroker** auf `127.0.0.1` geprüft werden. Der Test simuliert den Hub und schreibt Discovery- und Testnachrichten auf diesen Broker.

```sh
MQTT_TEST_PORT=18883 python -m unittest discover -s tests -v
```

Protokollreferenz: [CAPTRON MQTT Communication](https://docs.captron.com/de/trms/seh/mqtt-interface), [SMC-Statusregister](https://docs.captron.com/trms/seh/modbus-interface#smc-button-status-input-registers) und [CAPTRON smartLED MQTT Trainer Guide](https://docs.captron.com/application-notes/smartled-trainer-guide).
