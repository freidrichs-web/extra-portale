name: Aggiornamento Mensile Prezzi Immobiliari

on:
  schedule:
    - cron: '0 4 5 * *' # Ogni 5 del mese alle 04:00 UTC
  workflow_dispatch:    # Permette l'avvio manuale dalla scheda Actions

permissions:
  contents: write

jobs:
  update-prices:
    runs-on: ubuntu-latest

    steps:
      - name: Checkout repository dati
        uses: actions/checkout@v4

      - name: Setup Python
        uses: actions/setup-python@v5
        with:
          python-version: '3.11'

      - name: Clona e installa motore scraper
        run: |
          git clone https://github.com scraper_engine
          pip install -r scraper_engine/requirements.txt

      - name: Esegui aggiornamento mensile
        env:
          IMMOBILIARE_IT_PROXY: ${{ secrets.IMMOBILIARE_IT_PROXY }}
        run: |
          python scripts/aggiorna_mensile.py

      - name: Commit e Push dei CSV aggiornati
        run: |
          git config --local user.email "github-actions[bot]@https://github.com"
          git config --local user.name "github-actions[bot]"
          git add data/
          git diff --quiet && git diff --staged --quiet || (git commit -m "Aggiornamento prezzi mensile $(date +'%Y-%m')" && git push)
