# blindjury

[![CI](https://github.com/RobertoReale/blindjury/actions/workflows/ci.yml/badge.svg)](https://github.com/RobertoReale/blindjury/actions/workflows/ci.yml)

Dai lo stesso prompt a due agenti IA che non vedono l'uno il lavoro dell'altro, poi un terzo controlla i due
report e scrive la risposta finale.

Usa i programmi da riga di comando che hai già (Claude Code, Antigravity, Codex, Gemini CLI o altri che
configuri tu), quindi non chiede chiavi API proprie. Funziona su Windows e Linux ed è scritto in Python,
senza dipendenze.

[English](README.md)

```text
                  ┌─> agente 1, nella sua copia della cartella ─> report ─┐
il tuo prompt ────┤                                                       ├─> giudice ─> FINAL.md
                  └─> agente 2, nella sua copia della cartella ─> report ─┘
```

## Perché

Due modelli fanno errori diversi. Chiedere a entrambi e confrontare è utile, ma a mano è noioso, e se uno dei
due dirige il lavoro finisce per giudicare sé stesso. blindjury tiene separati i ruoli:

- **Revisori alla cieca.** Ogni agente lavora in una copia privata della cartella e non riceve il report
  dell'altro.
- **Report anonimi.** Il giudice vede "A" e "B" in ordine casuale. In fondo a `FINAL.md` trovi chi era chi.
- **Un giudice che verifica.** Riceve anche lui una copia della cartella, con l'istruzione di controllare le
  affermazioni invece di contare i voti, e di elencare che cosa ha scartato e perché.
- **Niente tagli.** I report lunghi arrivano al giudice come file, per intero.
- **Le interruzioni sono previste.** Se un agente esaurisce la quota, `blindjury resume` rifà solo ciò che
  manca, e l'agente riprende il report che aveva iniziato. La cartella viene fotografata all'inizio: un agente
  che parte ore dopo vede comunque gli stessi file.

## Installazione

Servono Python 3.10 o successivo e almeno uno dei programmi supportati, con l'accesso già fatto.

```bash
uv tool install git+https://github.com/RobertoReale/blindjury
# oppure
pipx install git+https://github.com/RobertoReale/blindjury
```

## Uso

Lancia `blindjury` e rispondi alle domande: i due agenti, il prompt, il giudice, le istruzioni per il giudice.

Oppure scrivi tutto in una riga:

```bash
blindjury run -r claude:opus -r agy:gemini-4-neon-high -j claude:opus -p prompt.md
```

Per far esaminare un progetto, indica la cartella e permetti agli agenti di eseguire comandi:

```bash
blindjury run -r claude:opus@high -r agy:gemini-4-neon-high -j claude:opus -p audit.md -w ./mio-progetto -a full
```

| Opzione | Significato |
|---|---|
| `-r`, `--reviewer AGENTE` | Un agente che riceve il prompt. Va indicata due volte, o più |
| `-p`, `--prompt FILE` | Il prompt; con `-` viene letto da stdin |
| `-j`, `--judge AGENTE` | Chi scrive la sintesi. Se manca, ottieni solo i report |
| `--judge-prompt FILE` | Le tue istruzioni per il giudice |
| `-w`, `--workspace CARTELLA` | La cartella che serve agli agenti. Ognuno ne riceve una copia |
| `-a`, `--access read\|full` | `read` (predefinito): niente comandi né modifiche. `full`: vedi [Sicurezza](#sicurezza) |
| `-t`, `--timeout MIN` | Minuti concessi a ogni agente, 120 se non indicato |
| `-o`, `--out CARTELLA` | Dove salvare. Predefinito: `blindjury-runs/<data>` |
| `--only N` | Per ora avvia solo il revisore N; il resto lo fa `resume` |

Un agente si scrive `CLI`, `CLI:MODELLO` o `CLI:MODELLO@IMPEGNO`, per esempio `claude`, `claude:opus`,
`claude:opus@high`.

### Altri comandi

```bash
blindjury doctor                      # quali programmi sono installati
blindjury doctor claude:haiku         # questo agente risponde davvero? (consuma un po' di quota)
blindjury resume CARTELLA             # completa ciò che manca
blindjury judge CARTELLA -j codex     # un nuovo verdetto sugli stessi report; il vecchio resta
blindjury judge-prompt > giudice.md   # le istruzioni predefinite del giudice, da modificare e passare con --judge-prompt
blindjury watch CARTELLA [judge|N]    # segui un agente in diretta: file letti e scritti, comandi, limiti
```

Nelle tue istruzioni per il giudice, `{count}` diventa il numero dei report. Il prompt originale e i report
vengono aggiunti sempre in automatico.

Mentre aspetta, ogni minuto blindjury dice che cosa ha fatto per ultimo ogni agente, per esempio
`still working: judge (12m 2s) - writes BLINDJURY_REPORT.md, 63 actions`. `watch` mostra lo stesso, una riga
per azione; `--all` mostra la storia dall'inizio. Funzionano con `claude` e `codex`, che riportano ogni azione
mentre la fanno; `agy`, `gemini` e i programmi personalizzati scrivono il loro output solo alla fine.

### Indice dei difetti

Le istruzioni predefinite del giudice chiudono il verdetto con un indice dei difetti verificati, uno per riga:

```text
ISSUE | AUTH-1 | P1 | src/auth.py
```

blindjury lo scrive anche come `issues.json` accanto a `FINAL.md`, per i programmi che lavorano sul verdetto,
e avvisa se il giudice doveva scrivere l'indice e non l'ha fatto. Nelle tue istruzioni per il giudice chiedi le
stesse righe, se vuoi `issues.json`.

### Dall'audit alle correzioni

blindjury trova i difetti e non modifica nulla. A correggerli può pensare
[phasekit](https://github.com/RobertoReale/phasekit): trasforma `issues.json` in un piano e lo esegue un task e
un commit alla volta, con i tuoi test verdi prima di ogni merge. In un progetto che ha già il suo `phasekit.json`
(`phasekit init`, con i gate impostati) e nessuna modifica in sospeso:

```bash
blindjury run -r claude:opus -r codex -j claude:opus -p audit.md -w . -a full -o ../audit
phasekit draft -File ../audit/issues.json
# leggi PLAN.md, poi fai il commit dei file che ti indica
phasekit auto -Detach
```

Tieni la cartella dell'audit fuori dal progetto, come qui: `phasekit draft` non parte se ci sono altri file da
committare. Leggi il piano prima di `auto`: anche un giudice può sbagliare, e questo è il momento in cui costa
meno accorgersene.

### Che cosa ottieni

```text
blindjury-runs/20261216-143000/
├── FINAL.md              la risposta del giudice
├── issues.json           i difetti verificati di FINAL.md: ID, gravità, posizione
├── reviewer-1/report.md  i due report, con i log completi e il prompt esatto inviato
├── reviewer-2/report.md
├── judge/
├── prompt.md
├── judge-prompt.md
└── run.json              stato dell'esecuzione, chi era A e chi era B
```

Il codice di uscita è 0 se tutto è finito, 1 per un errore nel comando, 3 se manca ancora qualcosa e 130 dopo
Ctrl+C.

## Programmi supportati

| Nome | Programma | Provato |
|---|---|---|
| `claude` | [Claude Code](https://code.claude.com/docs) | Esecuzioni reali, su Windows |
| `agy` | [Antigravity CLI](https://antigravity.google/docs/cli) | Solo avvio e gestione degli errori |
| `codex` | [Codex CLI](https://github.com/openai/codex) | Non ancora |
| `gemini` | [Gemini CLI](https://github.com/google-gemini/gemini-cli) | Non ancora |

Il resto (esecuzione in parallelo, limiti di tempo, interruzione, ripresa, giudizio) è coperto da test
automatici con un agente simulato su Windows, Linux e macOS. Le segnalazioni sugli altri programmi sono
benvenute.

### Aggiungerne un altro

Va bene qualsiasi programma che legga un prompt da stdin e stampi una risposta. Descrivilo in
`~/.blindjury.json`:

```json
{
  "clis": {
    "ollama": { "command": ["ollama", "run", "{model}"] }
  }
}
```

Poi usa `-r ollama:llama3:8b`. `{model}`, `{effort}` e `{prompt_file}` vengono sostituiti; aggiungi
`"stdin": false` se il programma legge il prompt da `{prompt_file}`. Un programma che non sa aprire file può
usare solo ciò che trova nel prompt: può giudicare report fino a 60.000 caratteri in totale, che vengono
inclusi nel prompt.

## Sicurezza

- Con `--access full` gli agenti **eseguono comandi sul tuo computer senza chiedere**. Partono in una copia e
  hanno l'istruzione di restarci, ma una copia non è una sandbox: un comando può comunque raggiungere il resto
  del disco e la rete. Usalo con prompt e progetti di cui ti fidi, o dentro un container.
- Con `--access read` gli agenti non hanno comandi né strumenti di modifica, nei limiti di ciò che ogni
  programma riesce a imporre. Per i programmi aggiunti da te vale la tua configurazione.
- Se durante l'esecuzione cambiano dei file nella cartella originale, blindjury dice quali.
- Le copie escludono collegamenti, `node_modules`, ambienti virtuali e cache. **Includono** tutto il resto,
  come i file `.env` e la storia git: gli agenti, e quindi i loro fornitori, possono leggerli.
- Ogni esecuzione consuma la quota dei tuoi account: due revisori più un giudice. Controlla se i tuoi piani
  fanno pagare l'uso extra.

## Limiti

- La cecità è pratica, non crittografica: gli agenti girano con lo stesso utente, e lo stile di un report può
  far intuire l'autore.
- Anche il giudice può sbagliare. Per le decisioni importanti leggi le sezioni su ciò che ha scartato e ciò
  che non ha verificato.
- Su Windows, mentre blindjury lavora, la selezione col mouse nella finestra è disattivata: una selezione
  aperta blocca ogni programma che scrive nella finestra, e quindi l'esecuzione. Modifica > Seleziona nel menu
  della finestra funziona ancora.

## Sviluppo

```bash
python -m pip install -e .
python -m unittest discover -s tests
```

## Progetti simili

[llm-council](https://github.com/0ri/llm-council) e [agent-council](https://github.com/yogirk/agent-council)
(revisione anonima), [Council](https://github.com/seeARMS/council) (una domanda a più CLI) e
[counselors](https://github.com/aarondfrancis/counselors) (revisioni in parallelo) hanno ispirato parti del
progetto. Nessun codice è stato copiato.

## Licenza

[MIT](LICENSE)
