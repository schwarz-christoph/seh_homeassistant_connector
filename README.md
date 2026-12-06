# CAPTRON SEH11 für Home Assistant

Der Connector verbindet einen CAPTRON SEH11 mit Home Assistant über MQTT. Der Hub zeigt Firmware, Verbindung und Anlernstatus. Ein SMC liefert ein Berührungsereignis und bietet Ringfarbe, Ringeffekt, Display, Berührungssperre und Adressanzeige.

## Über den Home-Assistant-Marketplace installieren

1. In Home Assistant **Einstellungen → Marketplace → Über Link hinzufügen** öffnen. `schwarz-christoph/seh_homeassistant_connector` eingeben und **CAPTRON SEH11** installieren. Falls Home Assistant nach dem Inhaltstyp fragt, **Integration** auswählen.
2. Unter **Einstellungen → Geräte & Dienste** die Integration **MQTT** mit dem Broker verbinden, auf dem der SEH11 angemeldet ist. MQTT Discovery muss aktiviert sein.
3. Unter **Integration hinzufügen** nach **CAPTRON SEH11** suchen. Device-ID und Produktsegment des Hubs genau wie im MQTT-Topic eingeben. Bereits adressierte SMC-Taster mit Adresse und optionalem Namen eintragen, einen pro Zeile, etwa `1000 Flur`.
4. Die Seite **CAPTRON SEH11** listet die eingerichteten Hubs. Unter **Einstellungen → Geräte & Dienste → MQTT → Geräte** erscheinen der Hub mit Verbindung, Firmware und Anlernmodus sowie die registrierten Taster. Wenn Home Assistant nach der Installation einen Neustart anbietet, diesen zuerst ausführen.

Die Integration nutzt Home Assistants MQTT-Verbindung. Für denselben Hub jeweils eine Instanz des Connectors betreiben.

<!-- ha-marketplace:exclude-start -->
## Als eigenständigen Dienst ausführen

1. In Home Assistant unter **Einstellungen → Geräte & Dienste** die Integration **MQTT** mit dem vorhandenen Broker verbinden. Der SEH11 muss beim selben Broker angemeldet sein. In der Beispielkonfiguration steht `10.20.0.15`. Verwende diese Adresse, wenn der Broker dort läuft.
2. Auf einem Rechner, der den Broker erreicht, das Repository öffnen und die Einstellungen kopieren.

   ```sh
   cp .env.example .env
   cp config.example.json config.json
   ```

3. In `.env` Broker-Adresse, Port und gegebenenfalls Broker-Zugangsdaten eintragen. In `config.json` die Device-ID des SEH11 eintragen. Sie steht auf dem Hub und muss einschließlich Groß-/Kleinschreibung mit dem CAPTRON-MQTT-Topic übereinstimmen. `product` ist das Produktsegment desselben Topics. Bei Bedarf zeigt die MQTT-Integration unter **Auf ein Topic hören** mit `captron.com/+/nd/+/Pub/#` die Topics eines bereits verbundenen Hubs.
4. Existierende SMC-Adressen unter `buttons` mit einem Namen eintragen, beispielsweise `"buttons": {"1000": "Flur", "1001": "Küche"}`. Für einen Hub ohne registrierte Taster kann die Liste leer bleiben. Sobald der Connector bekannte Taster verwaltet, übernimmt er die Polling-Liste sowie PRE-/POST-Konfiguration des Hubs.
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

6. In Home Assistant unter **Einstellungen → Geräte & Dienste → MQTT → Geräte** den Hub öffnen. Sobald seine Verbindung aktiv ist, bei einem vorhandenen Taster zweimal getrennt drücken und bei **Berührung** nachsehen, ob beide Ereignisse ankommen. Anschließend lassen sich Automationen auf dieses Ereignis auslösen.

Bei einem abweichenden Discovery-Präfix kann `HA_DISCOVERY_PREFIX` in `.env` gesetzt werden. Für TLS `MQTT_TLS=true` und den passenden Broker-Port setzen. Bei einer privaten CA zeigt `MQTT_CA_CERT` auf die CA-Datei. Im Docker-Betrieb muss diese Datei zusätzlich in den Container eingebunden sein.
<!-- ha-marketplace:exclude-end -->

## Neue Taster anlernen

1. Auf dem Hub-Gerät in HA **Anlernen starten** drücken. Der Connector reserviert die nächste fortlaufende hexadezimale Adresse ab `1000` und signalisiert das Anlernen mit einem cyanfarbenen Ring.
2. Den neuen physischen Taster berühren. CAPTRON adressiert den Anlernbefehl an alle angeschlossenen SMCs. Währenddessen nur den vorgesehenen Taster berühren.
3. In HA **Testdruck vorbereiten** drücken und den neuen Taster erneut berühren. Eine MQTT-Meldung von der reservierten Adresse bestätigt die Zuordnung. Der Taster erscheint anschließend als eigenständiges HA-Gerät.

Der Anlernstatus zeigt die reservierte Adresse. Jede Phase wartet bis zu 90 Sekunden. Nach einem Timeout oder Neustart bleibt die Adresse reserviert. Wenn der Taster bereits adressiert wurde, mit **Testdruck vorbereiten** fortfahren. Andernfalls mit **Anlernen starten** dieselbe Adresse erneut anbieten. Das SDK beschreibt keinen Abbruchbefehl für eine ausstehende Hardware-Adressvergabe. Solange eine Adresse reserviert ist, verarbeitet der Connector ausschließlich den Testdruck für die Registrierung und pausiert die regulären HA-Tasterereignisse. Beim ersten Anlernversuch empfiehlt sich ein einzeln angeschlossener Testtaster, bis das Verhalten der vorhandenen Firmware bekannt ist.

Die Marketplace-Integration speichert Tasterzuordnungen und Einstellungen im Konfigurationsverzeichnis von Home Assistant. Beim eigenständigen Dienst liegen sie in `data/state.json`. Das eingebundene Datenverzeichnis bleibt bei einem Container-Neustart erhalten.

## Funktionsumfang und Prüfung

- Die reguläre Berührung wird durch `POST_PRESSED_STATE` ausgelöst. Der Connector setzt den Taster zur nächsten Berührung in `PRE` zurück.
- Die MQTT-Polling-Konfiguration des SDK umfasst bis zu sechs Adressen pro Hub, einschließlich eines Tasterkandidaten beim Testdruck.
- Die Ringfarbe ist eine Auswahl aus sieben Farben und **Aus**. Ring und Display zeigen in HA die vom Connector gespeicherten Sollwerte, da das SDK für diese Befehle keinen bestätigten Istwert beschreibt. Ein leeres Displayfeld löscht die Anzeige. Eine Zahl zwischen 1 und 9999 wird zentriert, sonst sind bis zu vier 7-Segment-Zeichen möglich.
- Der Hub wird über `Get/MAM` geprüft. Nach einer erkannten Wiederverbindung sendet der Connector die gespeicherten Einstellungen und das Polling erneut. Der erste Betrieb setzt daher eine Firmware voraus, die auf `Get/MAM` mit Geräteinformationen antwortet.
- Erste Version für SMC-Taster. Externe LED-Streifen und Langdruck benötigen eigene Hardware-Validierung.

```sh
python -m unittest discover -s tests -v
```

Zusätzlich kann der MQTT-Ablauf gegen einen **separaten Testbroker** auf `127.0.0.1` geprüft werden. Der Test simuliert den Hub und schreibt Discovery- und Testnachrichten auf diesen Broker.

```sh
MQTT_TEST_PORT=18883 python -m unittest discover -s tests -v
```

Protokollreferenz: [CAPTRON MQTT Communication](https://docs.captron.com/de/trms/seh/mqtt-interface) und [CAPTRON smartLED MQTT Trainer Guide](https://docs.captron.com/application-notes/smartled-trainer-guide).
