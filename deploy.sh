#!/bin/bash
# Indica al sistema di eseguire questo file con Bash.

# Deploy del progetto dpteca sul server locale (Debian + Apache + Gunicorn + PostgreSQL).
# Questo script aggiorna codice, dipendenze, database e file statici, poi ricarica l'applicazione.

# Uso:
#   ./deploy.sh              # pull da GitHub + dipendenze + migrate + static + reload Gunicorn
#   ./deploy.sh --local      # senza git pull (solo applicativo locale)
#   ./deploy.sh --check      # solo controlli (venv, .env, django check)
#   ./deploy.sh -h|--help    # mostra questo riepilogo
#
# Variabili opzionali:
#   BRANCH=main REMOTE=origin ./deploy.sh
#   SERVICE_NAME=dpteca.service APP_URL=http://127.0.0.1:8001/ ./deploy.sh

set -euo pipefail
# -e: esce subito se un comando fallisce.
# -u: tratta come errore l'uso di una variabile non definita.
# -o pipefail: una pipeline fallisce se fallisce anche un solo comando interno.

ROOT="$(cd "$(dirname "$0")" && pwd)"
# Calcola il percorso assoluto della cartella in cui si trova questo script.

cd "$ROOT"
# Entra nella root del progetto, così i comandi successivi usano percorsi relativi stabili.

REMOTE="${REMOTE:-origin}"
# Nome del remote Git da cui fare pull. Se REMOTE non è impostata, usa "origin".

BRANCH="${BRANCH:-main}"
# Branch da aggiornare. Se BRANCH non è impostata, usa "main".

VENV="$ROOT/venv"
# Percorso dell'ambiente virtuale Python del progetto.

PYTHON="$VENV/bin/python"
# Interprete Python del venv: evita di usare il Python di sistema.

SKIP_PULL=0
# Flag: 0 = esegue git pull; 1 = salta il pull (modalità --local).

CHECK_ONLY=0
# Flag: 0 = deploy completo; 1 = esegue solo i controlli (modalità --check).

SERVICE_NAME="${SERVICE_NAME:-dpteca.service}"
# Nome del servizio systemd di Gunicorn. Sovrascrivibile dall'ambiente.

APP_URL="${APP_URL:-http://127.0.0.1:8001/}"
# URL locale su cui Gunicorn deve rispondere dopo il reload.

APACHE_SITES=(
    "dpteca.casanausicaa.it.conf"
    "dpteca.casanausicaa.it-ssl.conf"
)
# Elenco dei virtual host Apache attesi per HTTP e HTTPS.

usage() {
    # Stampa le istruzioni d'uso, togliendo il prefisso "# " dai commenti di intestazione.
    sed -n '4,16p' "$0" | sed 's/^# \{0,1\}//'
}

git_cmd() {
    # Esegue git senza gli helper di password di editor/IDE, così il pull usa le credenziali Git già configurate.
    env -u GIT_ASKPASS -u SSH_ASKPASS -u VSCODE_GIT_ASKPASS_NODE \
        -u VSCODE_GIT_ASKPASS_MAIN -u VSCODE_GIT_ASKPASS_EXTRA_ARGS \
        git "$@"
}

reload_gunicorn() {
    # Ricarica l'applicazione Python: prima tenta il restart systemd, altrimenti invia HUP al master Gunicorn.
    local master=""
    # PID del processo master di Gunicorn; parte vuoto e viene valorizzato sotto.

    if command -v systemctl >/dev/null 2>&1; then
        # systemctl è disponibile: si può interrogare o riavviare il servizio.
        if sudo -n systemctl restart "$SERVICE_NAME" 2>/dev/null; then
            # sudo -n: prova il restart senza chiedere password. Se riesce, il deploy può fermarsi qui.
            echo "✅ $SERVICE_NAME riavviato (sudo senza password)."
            return 0
        fi
        master="$(systemctl show -p MainPID --value "$SERVICE_NAME" 2>/dev/null || true)"
        # Se il restart non è permesso, legge comunque il PID master dal servizio systemd.
    fi

    if [[ -z "$master" || "$master" == "0" ]]; then
        # Se systemd non ha dato un PID valido, cerca il master Gunicorn tra i processi attivi.
        master="$(pgrep -f "$ROOT/venv/bin/gunicorn .*dpteca.wsgi:application" | head -n 1 || true)"
    fi

    if [[ -n "$master" ]] && kill -0 "$master" 2>/dev/null; then
        # kill -0 verifica che il processo esista ancora, senza terminarlo.
        kill -HUP "$master"
        # HUP chiede a Gunicorn di ricaricare i worker con il codice aggiornato.
        echo "✅ Gunicorn ricaricato con HUP (pid $master)."
        return 0
    fi

    echo "Errore: impossibile ricaricare Gunicorn ($SERVICE_NAME)." >&2
    # Nessun metodo di reload ha funzionato: segnala l'errore sullo standard error.
    return 1
}

wait_for_app() {
    # Dopo il reload attende che Gunicorn torni a rispondere sull'URL locale.
    local i
    # Contatore dei tentativi del ciclo.

    for i in 1 2 3 4 5 6 7 8 9 10; do
        # Prova fino a 10 volte, circa un secondo tra un tentativo e l'altro.
        if curl -fsS -o /dev/null "$APP_URL"; then
            # curl -f fallisce sugli errori HTTP; -sS resta silenzioso ma mostra gli errori; -o /dev/null scarta il body.
            echo "✅ Applicazione raggiungibile su $APP_URL"
            return 0
        fi
        sleep 1
        # Attende un secondo prima del tentativo successivo, dando tempo ai worker di ripartire.
    done
    echo "Errore: l'applicazione non risponde su $APP_URL dopo il reload." >&2
    return 1
}

while [[ $# -gt 0 ]]; do
    # Legge gli argomenti passati allo script, uno alla volta.
    case "$1" in
        -h|--help)
            usage
            # Mostra l'aiuto e termina senza fare deploy.
            exit 0
            ;;
        --local)
            SKIP_PULL=1
            # Salta git pull: usa solo i file già presenti sul server.
            shift
            # Consuma l'argomento appena letto e passa al successivo.
            ;;
        --check)
            CHECK_ONLY=1
            # Esegue solo i controlli preliminari, senza aggiornare né ricaricare.
            shift
            ;;
        *)
            echo "Opzione sconosciuta: $1" >&2
            usage >&2
            exit 1
            ;;
    esac
done

echo "🚀 Deploy dpteca"
echo "📁 Root: $ROOT"
echo ""

if [[ ! -x "$PYTHON" ]]; then
    # Senza interprete del venv il deploy non può installare dipendenze né lanciare Django.
    echo "Errore: venv non trovato in $VENV" >&2
    echo "Crea con: python3 -m venv venv && venv/bin/python -m pip install -r requirements.txt" >&2
    exit 1
fi

if [[ ! -f "$ROOT/.env" ]]; then
    # .env contiene SECRET_KEY, database e altre impostazioni di produzione.
    echo "Errore: manca .env — copialo da .env.example e compila SECRET_KEY, DEBUG=False e DB_PASSWORD." >&2
    if [[ -f "$ROOT/.env.example" ]]; then
        echo "   cp .env.example .env && chmod 600 .env" >&2
    fi
    exit 1
fi

chmod 600 "$ROOT/.env"
# Restringe .env a lettura/scrittura del solo proprietario, così password e token non restano leggibili ad altri.

echo "🔎 Django check..."
"$PYTHON" manage.py check
# Controlla la configurazione Django prima di toccare dipendenze, database o processi.

if [[ "$CHECK_ONLY" -eq 1 ]]; then
    echo "✅ Controlli ok."
    exit 0
    # In modalità --check si ferma qui: nessuna modifica a codice, DB o servizi.
fi

if [[ "$SKIP_PULL" -eq 0 ]]; then
    # Deploy normale: allinea il codice a GitHub prima di installare e migrare.
    if git_cmd rev-parse --is-inside-work-tree >/dev/null 2>&1; then
        echo "📥 Aggiornamento codice da $REMOTE/$BRANCH..."
        if ! git_cmd diff --quiet || ! git_cmd diff --cached --quiet; then
            # Avvisa se ci sono modifiche locali non committate: il pull potrebbe fallire o mescolarsi al lavoro in corso.
            echo "⚠️  Ci sono modifiche locali non committate: il pull potrebbe fallire."
            git_cmd status -sb
        fi
        git_cmd pull --ff-only "$REMOTE" "$BRANCH"
        # --ff-only accetta solo un avanzamento lineare; rifiuta merge automatici inattesi.
    else
        echo "⚠️  Non è un repository git: salto il pull."
    fi
else
    echo "ℹ️  Modalità --local: salto git pull."
fi

echo "📦 Installazione dipendenze..."
"$PYTHON" -m pip install -r requirements.txt --quiet
# Installa o aggiorna i pacchetti elencati in requirements.txt dentro il venv.

"$PYTHON" -m pip check
# Verifica che le dipendenze installate siano coerenti tra loro.

echo "🗄️  Migrazioni..."
"$PYTHON" manage.py migrate --noinput
# Applica le migrazioni Django al database senza chiedere conferme interattive.

echo "📁 Collectstatic..."
"$PYTHON" manage.py collectstatic --noinput
# Copia CSS, JS e immagini in STATIC_ROOT, da cui Apache può servirli.

echo "🔄 Ricarica applicazione..."
reload_gunicorn
# Fa ripartire Gunicorn così i worker caricano il codice appena aggiornato.

if command -v systemctl >/dev/null 2>&1; then
    if sudo -n systemctl reload apache2 2>/dev/null; then
        # Se sudo senza password è disponibile, ricarica Apache dopo il reload di Gunicorn.
        echo "✅ Apache ricaricato (sudo senza password)."
    else
        echo "ℹ️  Apache resta attivo come reverse proxy; il codice Python è stato ricaricato in Gunicorn."
        # Senza sudo il reverse proxy resta com'è: per il codice Python basta il reload di Gunicorn.
    fi
fi

wait_for_app
# Conferma che l'applicazione risponde di nuovo su 127.0.0.1:8001.

echo ""
echo "📋 Siti Apache dpteca:"
for site in "${APACHE_SITES[@]}"; do
    # Controlla se ciascun virtual host è abilitato in sites-enabled.
    if [[ -e "/etc/apache2/sites-enabled/$site" ]]; then
        echo "  ✅ $site"
    else
        echo "  ⏸️  non abilitato: $site  (sudo a2ensite $site && sudo systemctl reload apache2)"
    fi
done

echo ""
echo "✅ Deploy completato."
