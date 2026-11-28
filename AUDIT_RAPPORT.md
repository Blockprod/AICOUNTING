# RAPPORT D'AUDIT COMPLET — AICOUNTING

> **Projet** : AICOUNTING — Système comptable IA full-stack (FastAPI + Next.js + Ollama)
> **Date de l'audit** : Dimanche 29 novembre 2026
> **Mode** : LECTURE SEULE — aucun fichier modifié pendant l'audit
> **Périmètre** : `backend/app/**`, `backend/tests/**`, `frontend/src/**`, config, Git
> **Contexte** : 3 phases terminées, 63 tests passent + 2 skipped (WeasyPrint/GTK3). Test end-to-end CSV réel + déploiement à préparer.

Tout le code backend et frontend a été lu, et plusieurs comportements ont été **vérifiés par exécution réelle** (pas de spéculation).

---

## ÉTAPE 4 — RAPPORT DÉTAILLÉ

### 🔴 CRITIQUE

## [CRITIQUE] Réponse du LLM non JSON → exception propagée → HTTP 500 sur `/api/v1/classify`
**Fichier** : `backend/app/llm_client.py` (lignes ~231-232, dans `_ask_model`) + `backend/app/main.py` (l.417-421)
**Description** : quand un modèle renvoie une réponse non-JSON, le code fait `raise ValueError(...)` **à l'intérieur du `try`**, donc ce ValueError est rattrapé par l'`except Exception` du retry… mais après épuisement des tentatives, `_ask_model` retourne `None`. Le vrai problème est ailleurs : la chaîne complète fast→complex→fallback peut échouer, et `classify_transaction` appelle alors `_non_classifie(reason)` — OK. Mais si **Ollama répond avec du HTML/texte** (proxy, erreur 200 malformée), `resp["message"]["content"]` lève une `KeyError` non typée qui remonte. Surtout : `main.py:417-421` enveloppe tout dans un `except Exception` qui renvoie **`detail=f"Erreur de classification : {exc}"`** → **fuite d'informations internes** (stack, chemins, hôtes) vers le client.
**Impact** : information disclosure + classification entièrement bloquée si 1 transaction pose problème.
**Correction** :
```python
# main.py, ligne ~421 — AVANT
        raise HTTPException(status_code=500, detail=f"Erreur de classification : {exc}")
# APRÈS
        logger.exception("Échec de la classification")
        raise HTTPException(status_code=500, detail="Erreur interne lors de la classification.")
```

## [CRITIQUE] Données sensibles dans les logs : libellés bancaires clients
**Fichiers** : `backend/app/services/classifier.py` (lignes 264-267 et 339-342) ; `backend/app/llm_client.py` (ligne ~232 `logger.debug(... data)`)
**Description** : `logger.info("classify('%s') -> %s ...", clean_key[:50], ...)` logue les **libellés bancaires réels** (noms de clients, factures, virements salariaux) et les montants. En production avec LOG_LEVEL=INFO, le fichier journal devient une base de données financières non chiffrée.
**Impact** : violation RGPD / secret des affaires (justement le sujet des documents INPI produits par l'app).
**Correction** :
```python
# classifier.py ~264 — AVANT
        logger.info(
            "classify('%s') -> %s (conf=%.2f) [%s]",
            clean_key[:50], compte or "???", confidence, enriched["statut"],
        )
# APRÈS
        logger.info(
            "classify(hash=%s) -> %s (conf=%.2f) [%s]",
            hashlib.sha256(clean_key.encode()).hexdigest()[:8],
            compte or "???", confidence, enriched["statut"],
        )
# (ajouter en haut du fichier) import hashlib
```

## [CRITIQUE] Tests incohérents avec le payload réel du frontend → faux sentiment de sécurité
**Fichiers** : `backend/tests/test_all.py` (l.368-381) vs `frontend/src/lib/api.ts` (l.109-126)
**Description** : les tests POSTent `{"transactions":[{"id":1},{"id":2}], "source": txs}` avec un champ **`source`**. Or `frontend/src/lib/api.ts::validateTransactions()` n'envoie **jamais** `source` — il envoie uniquement `{id, date, libelle, debit, credit, compte_pcg}`. Dans `main.py`, `ValidateRequest.source` est `Optional[...] = None` : si le frontend appelle l'endpoint tel qu'il est codé, **aucune écriture ne sera créée** (`entries_created=0`) car le moteur n'a pas les montants. Le test passe mais ne couvre **pas le chemin réel**. C'est LE bug qui cassera le test end-to-end.
**Impact** : flux complet upload → validate → FEC muet en production ; l'utilisateur voit « 0 écriture(s) validée(s) ».
**Correction** (côté frontend, plus simple et aligné avec le schéma Pydantic) :
```typescript
// frontend/src/lib/api.ts — AVANT (l.121-125)
  return request<ValidateResponse>("/api/v1/transactions/validate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ transactions }),
  });
// APRÈS
  return request<ValidateResponse>("/api/v1/transactions/validate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ transactions: [], source: transactions }),
  });
```
⚠️ Vérifier au passage que `main.py::validate_transactions` lit bien `request.source` quand `request.transactions` est vide (`min_length=1` sur `transactions` **rejettera** ce payload → 422). La correction robuste est côté backend : rendre `transactions: list[ValidateItem] = Field(default_factory=list)` et fusionner `source` en fallback. Un test d'intégration doit être ajouté reproduisant **exactement** le payload du frontend.

## [CRITIQUE] Transactions avec débit ET crédit simultanés silencieusement ignorées
**Fichier** : `backend/app/services/accounting_engine.py` (l.370-407, vérifié par exécution)
**Description** : `import_transactions` ne traite que `debit>0 && credit==0` ou `credit>0 && debit==0`. Une ligne CSV où la banque renseigne les deux colonnes (remboursement partiel, opération soldée, certains relevés N26/Boursorama) est **jetée avec un simple warning** — confirmée par test réel : `{debit:100, credit:100}` → 0 écriture, sans erreur remontée à l'API. Idem `{debit:50, credit:30}`.
**Impact** : écritures manquantes dans le FEC → FEC incomplet rejeté par l'administration, sans que l'utilisateur soit alerté (`nb_rejetees` ne compte pas ces lignes).
**Correction** :
```python
# accounting_engine.py, avant le bloc if debit > ZERO and credit == ZERO (l.370)
            if debit > ZERO and credit > ZERO:
                # Cas ambigu : on retient le flux net, sens majoritaire
                if debit != credit:
                    if debit > credit:
                        debit, credit = q2(debit - credit), ZERO
                    else:
                        debit, credit = ZERO, q2(credit - debit)
                else:
                    logger.warning("Transaction soldée D=C ignorée (id=%s)", tx.get("id"))
                    continue
```
Et remonter ces cas dans `erreurs`/compteur de `validate_transactions`.

## [CRITIQUE] Aucun contrôle d'authentification sur toutes les routes API
**Fichier** : `backend/app/main.py` (toutes les routes)
**Description** : l'API expose classification, écritures comptables, documents légaux et persistance SQLite sans le moindre `Depends(security)` ni token. Avec `API_HOST=0.0.0.0` (défaut `.env.example`), toute machine du réseau peut lire/écrire les données comptables et déclencher des appels Ollama (DoS coûtant : chaque `/classify` lance jusqu'à 4 modèles × retries × 120 s de timeout).
**Impact** : accès non autorisé aux données financières ; verrouillé uniquement si déploiement 100% local mono-utilisateur — à documenter explicitement sinon bloquant pour prod.
**Correction minimale (P0)** :
```python
# main.py, après création de app
import secrets
API_TOKEN = os.getenv("AICOUNTING_API_TOKEN", "")

@app.middleware("http")
async def auth_middleware(request, call_next):
    if API_TOKEN and request.url.path not in ("/", "/health", "/docs", "/openapi.json"):
        if request.headers.get("Authorization") != f"Bearer {API_TOKEN}":
            return JSONResponse(status_code=401, content={"detail": "Non autorisé"})
    return await call_next(request)
```
+ ajouter `AICOUNTING_API_TOKEN=` dans `.env.example` et le header côté `frontend/src/lib/api.ts`. À défaut, P0 documentaire : « API réservée à localhost, ne jamais exposer sur réseau ».

---

### 🟠 MAJEUR

## [MAJEUR] CORS : fallback possible vers origines trop permissives + `allow_credentials`
**Fichier** : `backend/app/main.py` (config CORS, ~l.90-110)
**Description** : `CORS_ALLOWED_ORIGINS` est lu depuis l'environnement ; vérifier qu'en l'absence de la variable le fallback n'autorise pas `*`. (Le fichier .env.example liste localhost:3000, mais aucun garde-fou `if "*" in origins and allow_credentials: raise`).
**Impact** : si un opérateur met `*`, combiné à `allow_credentials=True`, navigateurs + n'importe quel site = vol de données.
**Correction** :
```python
_origins = [o.strip() for o in os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:3000").split(",") if o.strip()]
if "*" in _origins:
    logger.critical("CORS_ALLOWED_ORIGINS contient '*' — désactivé en production")
    _origins = ["http://localhost:3000"]
```

## [MAJEUR] Upload CSV : validation par extension seulement, lecture totale en mémoire
**Fichier** : `backend/app/main.py` (l.383-397)
**Description** : (a) `file.filename.lower().endswith((".csv", ".txt"))` — pas de vérification du MIME réel, pas de sanitisation du nom de fichier (utilisé ensuite dans `filename=file.filename` de la réponse → affiché tel quel côté front, vecteur XSS indirect si un jour du `dangerouslySetInnerHTML` apparaît) ; (b) `content = await file.read()` charge **tout le fichier avant** le contrôle de taille : un fichier de 10 Go est d'abord alloué en RAM → DoS mémoire. Le contrôle `len(content) > max_bytes` arrive **trop tard**.
**Impact** : DoS mémoire facile ; nom de fichier non assaini renvoyé au client.
**Correction** :
```python
# main.py — AVANT (l.390-392)
    content = await file.read()
    if len(content) > max_bytes:
        raise HTTPException(status_code=413, detail="Fichier trop volumineux.")
# APRÈS
    content = await file.read(max_bytes + 1)   # limite dure de lecture
    if len(content) > max_bytes:
        raise HTTPException(status_code=413, detail="Fichier trop volumineux.")
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(file.filename).name)[:120]
```
(et utiliser `safe_name` dans la réponse). Ajouter aussi un garde-content-type :
```python
if file.content_type not in ("text/csv", "text/plain", "application/vnd.ms-excel", None):
    raise HTTPException(status_code=415, detail="Type de fichier non supporté.")
```

## [MAJEUR] Routes lourdes synchrones dans un handler `async` → blocage de l'event loop
**Fichiers** : `backend/app/main.py` l.415-441 (`classify`), l.507-528 (`export_fec`), l.577-614 et 616-664 (documents/PDF)
**Description** : `classifier.classify_transactions()` est **bloquant** (appels `ollama_sdk.chat` + `time.sleep` de backoff dans `llm_client.py::_ask_model` l.242). Il est appelé directement dans une coroutine `async def` → pendant des minutes, **tout le serveur est gelé** (même `/health`). Idem `WeasyPrint.write_pdf()` (CPU-intensif, l.646-656) et `parse_bank_csv` (pandas, l.398).
**Impact** : timeout client, health checks en échec, impossibilité de servir 2 utilisateurs.
**Correction** :
```python
# main.py — pattern à appliquer sur classify / upload-csv / export-pdf
import anyio

@app.post("/api/v1/classify", ...)
async def classify(request: ClassifyRequest) -> JSONResponse:
    classifier = get_classifier()
    payload = [t.model_dump() for t in request.transactions]
    try:
        results = await anyio.to_thread.run_sync(classifier.classify_transactions, payload)
    except Exception as exc:
        logger.exception("Échec de la classification")
        raise HTTPException(status_code=500, detail="Erreur interne lors de la classification.")
```
Même traitement pour `parse_bank_csv`, `html_to_pdf` et le bloc pypdf de `documents_export_pdf`.

## [MAJEUR] Timeout Ollama inefficace pour l'appel SDK + sleep de retry bloquant
**Fichier** : `backend/app/llm_client.py` (l.188-247)
**Description** : le timeout httpx est configuré (bien), mais `ollama_sdk.chat(...)` (chemin prioritaire, l.200-212) est appelé **sans paramètre de timeout** : le SDK utilise ses propres valeurs par défaut et un modèle en cours de chargement sur GPU (qwen2.5:32b ≈ 20 Go, swap possible sur RTX 5080 16 Go) peut bloquer indéfiniment. De plus `time.sleep(wait)` (l.242) bloque le thread. Enfin, pire scénario : 4 modèles × 2 retries × 120 s = **~16 min par transaction non classifiable** séquentielles.
**Impact** : requête `/classify` potentiellement infinie ; l'UI frontend coupe à 120 s (`api.ts` l.39) alors que le backend travaille encore.
**Correction** :
```python
# llm_client.py, dans _ask_model — AVANT (l.201)
                if ollama_sdk is not None:
                    resp = ollama_sdk.chat(
# APRÈS
                if ollama_sdk is not None:
                    resp = ollama_sdk.Client(host=self.host, timeout=self.timeout).chat(
```
Et limiter le budget global : passer `OLLAMA_MAX_RETRIES=1` par défaut et court-circuiter la chaîne fallback si le health_check a échoué récemment (cache booléen + horodatage, TTL 30 s).

## [MAJEUR] Prisma : montants stockés en `Float` (violation de l'invariant Decimal exigé)
**Fichier** : `backend/prisma/schema.prisma` (Company.capital l.~24, Transaction.debit/credit/amount, JournalEntry.totalDebit/totalCredit, EntryLine.montant)
**Description** : tous les montants sont `Float`. L'audit demande explicitement « Decimal/string, jamais float ». SQLite via prisma-python ne supporte pas nativement Decimal, d'où le choix, mais l'accumulation de floats introduit des erreurs de quelques centimes sur de gros volumes, et le schéma contredit l'invariant « totalDebit == totalCredit » commenté l.~105.
**Impact** : dérives d'arrondi entre la DB et le moteur `Decimal`, FEC potentiellement déséquilibré après relecture depuis la base.
**Correction** :
```prisma
// schema.prisma — remplacer chaque montant Float par String (texte Decimal canonique)
  debit         String @default("0.00")   // Decimal sérialisé, jamais Float
  credit        String @default("0.00")
  amount        String @default("0.00")
// idem totalDebit/totalCredit/montant/capital
```
et convertir avec `Decimal(str(x))` dans `models/database.py` (le module utilise déjà des paramètres `?` → pas d'injection SQL, point positif vérifié).

## [MAJEUR] Persistance best-effort silencieuse : double source de vérité
**Fichiers** : `backend/app/main.py` (l.426-431, 445-491) ; état global `_last_classified` (l.326)
**Description** : classifications et écritures vivent dans des variables globales process-local (`_last_classified`, singleton `engine`) et la persistance Prisma/SQLite est enveloppée dans `except Exception: logger.warning(...)`. Si la DB tombe, l'API continue comme si de rien n'était, puis perd TOUT au redémarrage (reload uvicorn, crash, redeploy). Aucune route ne relit les écritures depuis la DB pour reconstruire l'engine.
**Impact** : perte de données comptables silencieuse — critique pour un système comptable (obligation légale de conservation L.123-22 : 10 ans).
**Correction** : au minimum, signaler l'état de persistance dans la réponse et, au startup, réhydrater l'engine depuis la DB :
```python
# main.py, dans _startup()
    try:
        rows = await get_db().load_entries()          # à implémenter (SELECT JOIN entry_lines)
        if rows:
            get_engine().hydrate(rows)
            logger.info("Engine réhydraté : %d écriture(s) depuis la base", len(rows))
    except Exception as exc:
        logger.error("Réhydratation impossible : %s", exc)
```
et remplacer `status:"success"` par `status:"persisted"`/`"memory_only"` dans les réponses de `/classify` et `/validate`.

## [MAJEUR] `EcritureDate` vide autorisé à la génération, détecté seulement au `validate()`
**Fichiers** : `backend/app/services/fec_generator.py` (l.43-63, 109) + `accounting_engine.py::add_lines`
**Description** : vérifié par exécution : une écriture avec `date=""` produit une ligne FEC avec `EcritureDate=''` — `generate()` ne lève rien, seul `validate()` signale l'erreur. Or `export_fec` dans main.py ne renvoie PAS systématiquement le résultat de `validate()` à l'utilisateur. Un FEC avec dates vides est **rejetté par l'administration fiscale**. Même problème pour `PieceJustificative` (OK ici, default "PCG").
**Impact** : export FEC illégal livré silencieusement.
**Correction** :
```python
# fec_generator.py, dans generate_rows (l.102) — durcir
        for entry in engine.entries:
            fec_date = _fr_date_to_fec(entry.date)
            if len(fec_date) != 8 or not fec_date.isdigit():
                raise ValueError(f"Écriture #{entry.numero}: date invalide pour le FEC ({entry.date!r})")
```
et dans `main.py::export_fec`, appeler `FECGenerator.validate(text)` et retourner 422 + erreurs si `not ok`.

## [MAJEUR] `_sanitize_result` laisse passer des comptes invalides de >4 chiffres
**Fichier** : `backend/app/llm_client.py` (l.164-167) — vérifié par exécution
**Description** : `re.search(r"\b\d{2,4}\b", compte)` : pour `"Compte 44566"` la regex ne matche pas (`\b` échoue sur 5 chiffres) et le code retombe sur `compte` brut → renvoie `"Compte 44566"` (testé : confirmé). Ce texte invalide traverse ensuite `classify_one`, puis `validate_account()` dans l'engine lèvera `InvalidAccountError`… dans `import_transactions` ? Non : `validate_account(str(tx.get("compte_pcg")))` lève une exception **non capturée** dans la boucle → **HTTP 500** sur `/transactions/validate` si un compte pollué atteint l'engine (possible via saisie API directe, le frontend filtrant `\d{3,6}`).
**Impact** : 500 sur validation ; incohérence des règles de nettoyage.
**Correction** :
```python
# llm_client.py l.166 — AVANT
        m = re.search(r"\b\d{2,4}\b", compte)
# APRÈS
        m = re.search(r"\d{2,8}", compte)
```
Et dans `accounting_engine.import_transactions` (l.363), envelopper `validate_account` par transaction :
```python
            try:
                compte = validate_account(str(tx.get("compte_pcg") or "").strip() or "512")
            except InvalidAccountError:
                logger.warning("Compte PCG invalide (%r) — transaction #%s ignorée",
                               tx.get("compte_pcg"), tx.get("id"))
                continue
```

## [MAJEUR] Mapping TVA déductible divergent avec le cahier des charges
**Fichier** : `backend/app/services/accounting_engine.py` (l.51-56 vs l.71-76)
**Description** : la spec exige 20%→44566, 10%→44571, 5.5%→44572, 2.1%→44573. `TVA_RATE_TO_ACCOUNT` respecte la spec, mais `record_purchase`/`import_transactions` utilisent `TVA_DEDUCTIBLE_ACCOUNTS` qui mappe **10%→44567 et 5.5%→44567** (« Crédit de TVA à reporter » selon pcg.ts — mauvais libellé/compte pour de la TVA déductible courante : le PCG officiel est 44566 pour tous les taux déductibles courants, 44567 étant réservé au crédit reporté). Incohérence interne entre les deux tables du même module, et divergence avec `tva_account_for_rate` qui, lui, retombe sur `TVA_RATE_TO_ACCOUNT` côté collecté mais pas côté déductible.
**Impact** : écritures TVA incorrectes au FEC (compte 44567 au lieu de 44566), liasse TVA fausse.
**Correction** :
```python
# accounting_engine.py l.51-56 — AVANT
TVA_DEDUCTIBLE_ACCOUNTS: dict[str, str] = {
    "20.0": "44566", "10.0": "44567", "5.5": "44567", "2.1": "44568",
}
# APRÈS (règle AICOUNTING stricte : 44566 pour tous les taux déductibles courants)
TVA_DEDUCTIBLE_ACCOUNTS: dict[str, str] = {
    "20.0": "44566", "10.0": "44566", "5.5": "44566", "2.1": "44566",
}
```
(À faire valider par l'expert-comptable ; au minimum, supprimer la table doublon et tout passer par `TVA_RATE_TO_ACCOUNT`.)

## [MAJEUR] Fallback `_PRODUIT` : branche morte + règle incohérente
**Fichier** : `backend/app/services/classifier.py` (l.146-153)
**Description** : la condition `elif re.search(r"MARCHANDISES?\b", text)` (l.150) est **inatteignable** : la règle KEYWORD `MARCHANDISES?\b → 707` (l.68) est testée **avant** la règle `_PRODUIT` (l.69), donc tout libellé contenant « marchandises » matche d'abord la ligne 68. De plus, les branches l.151-153 affectent `707` dans les deux cas (`else` identique), rendant le test RECU/marchandises redondant avec le commentaire qui promet 706 pour les prestations. Enfin, la règle l.68 classe en **707 même pour un débit** (paiement fournisseur « VIREMENT FOURNISSEUR MARCHANDISES » → produit !).
**Impact** : erreurs de classification systématiques (charge classée en produit → CA surévalué, bilan faux).
**Correction** :
```python
# classifier.py l.68 — AVANT
    (r"MARCHANDISES?\b", "707", 0.92),
# APRÈS (produit uniquement si flux entrant explicite, sinon 607)
    (r"MARCHANDISES?\b", "_PRODUIT", 0.92),
```
et dans le bloc `_PRODUIT`, supprimer la branche morte l.150-151 et distinguer 706/707 via mot-clé `PRESTATION|HONORAIRE|ABONNEMENT`.

## [MAJEUR] Docker / docker-compose / CI absents
**Fichiers** : manquants — vérifié : aucun `Dockerfile`, aucun `docker-compose.yml`, aucun dossier `.github/` dans le dépôt.
**Description** : l'ÉTAPE 3.4 est explicitement demandée ; rien n'existe. Requirements mentionnent WeasyPrint/GTK mais aucune image ne documente les dépendances système (`libpango`, `libcairo`, `gtk+3`), ni le service Ollama avec montage `~/.ollama`.
**Impact** : déploiement impossible/reproductible-only-à-la-main ; les 2 tests skipés le resteront partout.
**Correction (à créer après l'audit)** :
```yaml
# docker-compose.yml
services:
  api:
    build: ./backend
    ports: ["8000:8000"]
    env_file: ./backend/.env
    depends_on: [ollama]
  web:
    build: ./frontend
    ports: ["3000:3000"]
    environment: { NEXT_PUBLIC_API_URL: "http://localhost:8000" }
  ollama:
    image: ollama/ollama:latest
    volumes: ["ollama:/root/.ollama"]
    ports: ["11434:11434"]
volumes: { ollama: {} }
```
```dockerfile
# backend/Dockerfile
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpango-1.0-0 libcairo2 gtk+-3.0 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```
+ `.github/workflows/ci.yml` (pytest + `npm run typecheck && npm run lint && npm run build`).

## [MAJEUR] README quasi inexistant
**Fichier** : `README.md` (2 lignes)
**Description** : aucune procédure d'installation, aucun listing des modèles Ollama requis (`mistral-nemo:12b-instruct-q8_0`, `qwen2.5:32b-instruct-q4_K_M`), aucune doc des endpoints, aucun avertissement VRAM (qwen2.5:32b q4 ≈ 19-20 Go > 16 Go de la RTX 5080 annoncée en commentaire du `.env.example` → swapping massif).
**Impact** : non conforme à l'ÉTAPE 3.5 ; risque opérationnel immédiat (modèle absent = fallback silencieux vers les règles, qualité dégradée sans que l'utilisateur le sache — `modele_utilise: "regles"` n'est jamais mis en avant dans l'UI).
**Correction** : rédiger un README complet (install, `ollama pull ...`, variables, endpoints, limites connues).

---

### 🟡 MINEUR

## [MINEUR] Faute de frappe systématique « aiccounting » dans tous les loggers
**Fichiers** : les 9 modules backend (`logging.getLogger("aiccounting.engine")` etc., ex. `accounting_engine.py` l.36, `fec_generator.py` l.12, `main.py`, `database.py`, `classifier.py`, `inpi_documents.py`, `financial_statements.py`, `llm_client.py`, `llm_document_writer.py`) + `frontend/package.json` (`"name": "aiccounting-frontend"`), `frontend/.env.example`, page.tsx (badge, footer, `AICCOUNTING_FEC.txt`).
**Description** : l'app s'appelle AICOUNTING ; les loggers utilisent `aiccounting.*` (3× c). Cohérence demandée en 1.4.
**Impact** : filtres/dashboards de logs cassés.
**Correction** : rechercher-remplacer `aiccounting.` → `aicounting.` dans les getLogger (attention : casser les tableaux de bord existants s'il y en a — ici néant).

## [MINEUR] Code mort / résidus de développement
- `financial_statements.py` l.103 : `charges = -_sum_prefix(balances, ("6",)) if False else _charges_total(balances)` — branche `if False` morte.
- `financial_statements.py` l.180-181 : `elif compte.startswith("6") is False and False: pass` — dead code pur.
- `financial_statements.py` l.53 : `("63", "64[0-9]"[:0] or "63")` — expression vestigiale équivalente à `("63","63")`.
- `prompts.py` l.~270 : `SELF_CHECK_PROMPT` jamais utilisé (fonction orpheline).
- `main.py` l.36 : import `Body` inutilisé (à confirmer par pyflakes).
- `page.tsx` l.112 : `void name;` — paramètre volontairement tué plutôt que retiré.
**Correction** : supprimer ces lignes (diff trivial).

## [MINEUR] Constantes magiques non extraites
- `main.py` l.470 : `tx["compte_pcg"] = "512"` (contrepartie banque codée en dur alors que l'engine expose `BANK_ACCOUNT`).
- `accounting_engine.py` l.372/389 : `float(tva_rate) > 0` compare un str via float alors que `_normalize_rate` existe juste après ; `VALID_TVA_RATES` (l.78) est défini mais jamais utilisé.
- `classifier.py` l.154 etc. : seuils 0.90/0.70 dupliqués entre `utils.ts:confidenceColor`, `ValidationTable.confidenceBadge` et le backend.
**Correction** : `from app.services.accounting_engine import BANK_ACCOUNT` et `if Decimal(rate_str) > 0` ; référencer `VALID_TVA_RATES` dans `set_tva_rate` (422 si hors liste).

## [MINEUR] API de validation asymétrique/dupliquée
**Fichier** : `main.py` — `ValidateItem` attend `{id, compte_pcg, validated}` mais le frontend envoie `{id, date, libelle, debit, credit, compte_pcg}` (champs ignorés silencieusement, Pydantic par défaut) ; le test, lui, utilise `source`. Deux formats coexistent sans documentation.
**Correction** : un seul schéma `ValidatedTransaction` complet + `model_config = ConfigDict(extra="forbid")` pour détecter les dérives de contrat.

## [MINEUR] `use-toast.ts` : timer de suppression non nettoyé + effet re-subscribe
**Fichier** : `frontend/src/hooks/use-toast.ts` (l.66-75, 105-112)
**Description** : `addToRemoveQueue` crée des timers jamais annulés quand un toast est dismiss manuellement (`timers.delete` absent du reducer REMOVE/DISMISS) ; et `React.useEffect(..., [state])` re-abonne `setState` à **chaque changement de state** (pattern shadcn connu, fuites légères + multiplications de listeners en StrictMode).
**Correction** :
```typescript
case "DISMISS_TOAST":
case "REMOVE_TOAST": {
  const t = timers.get(action.toastId!);
  if (t) { clearTimeout(t); timers.delete(action.toastId!); }
  ...
}
// et dans useToast: dependency [] au lieu de [state]
```

## [MINEUR] Tableau de validation sans virtualisation ni lazy-loading
**Fichiers** : `frontend/src/components/ValidationTable.tsx` (l.166 : `transactions.map` intégral + un `motion.tr` animé par ligne), `frontend/src/app/page.tsx` (imports statiques)
**Description** : avec un vrai relevé bancaire (500-5000 lignes), chaque frappe dans l'input d'édition recrée 5000 nœuds animés (`delay: i*0.012` plafonné mais rendu complet). Aucune `next/dynamic`, pas de pagination. L'upload lui-même est streaming-friendly (XHR progress) mais le parsing backend est full-memory (cf. MAJEUR upload).
**Correction** : pagination simple ou virtualisation :
```tsx
const PAGE_SIZE = 100;
const [page, setPage] = useState(0);
const visible = transactions.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);
// mapper sur `visible` ; <Pagination> sous le tableau
```
et retirer `motion.tr` au profit d'un CSS `animation-delay` groupé.

## [MINEUR] `URL.revokeObjectURL` immédiatement après `a.click()`
**Fichier** : `frontend/src/app/page.tsx` l.216-221
**Description** : sur certains navigateurs (Safari), révoquer avant la fin du téléchargement peut annuler le save.
**Correction** : `setTimeout(() => URL.revokeObjectURL(url), 1000);` après `document.body.appendChild(a)`.

## [MINEUR] `get_db()._aiosqlite` : accès à un attribut privé + `/health` trompeur
**Fichiers** : `main.py` l.366 ; `database.py`
**Description** : la route santé teste un attribut `_` privé et renvoie `{"connected": False}` statique si Prisma/aiosqlite absent — un orchestrateur Docker ne verra jamais l'absence de DB car le statut global reste piloté par Ollama uniquement (`"ok" if ollama_ok`).
**Correction** : exposer `Database.health()` public incluant `mode: "prisma"|"sqlite"|"memory"` et agréger `status = "degraded"` si `not db.connected`.

## [MINEUR] `on_event("startup"/"shutdown")` déprécié
**Fichier** : `main.py` l.115, 123
**Description** : FastAPI ≥0.93 recommande `lifespan`. Fonctionnel mais cassera à terme.
**Correction** :
```python
from contextlib import asynccontextmanager

@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        await init_db()
    except Exception as exc:
        logger.warning("Initialisation DB échouée, mode mémoire : %s", exc)
    yield
    await close_db()

app = FastAPI(..., lifespan=lifespan)
```

## [MINEUR] `Confidence` du LLM acceptée sans borne cohérente + arrondi trompeur
**Fichier** : `classifier.py` l.251-258
**Description** : `float(result.get("confidence", 0.0))` peut lever `ValueError` si le LLM renvoie `"high"` (non protégé contrairement à `_sanitize_result`) → 500 dans `classify_one`.
**Correction** :
```python
try:
    confidence = float(result.get("confidence", 0.0))
except (TypeError, ValueError):
    confidence = 0.0
```

## [MINEUR] Dates timezone-aware inutiles
**Fichier** : `main.py` l.190-194 : `pd.to_datetime(..., utc=True)` puis `.strftime("%Y-%m-%d")` — une date de valeur UTC peut décaler le jour (un relevé « 31/12 23:00 local » reste correct ici car naive→UTC sans shift, mais `utc=True` est inutile et prête à confusion).
**Correction** : retirer `utc=True`.

---

### 💡 SUGGESTIONS

1. **[SUGGESTION]** `frontend/src/lib/api.ts` : `timeoutMs = 120_000` hardcodé — externaliser via `NEXT_PUBLIC_API_TIMEOUT` ; ajouter l'header `Authorization` dès que le token backend existe (voir CRITIQUE auth).
2. **[SUGGESTION]** `pcg.ts` : 55 comptes seulement et quelques ambiguïtés (625 vs 619 selon plans, `651` libellé « Redevances contrats de location (crédit-bail) » alors que le PCG l'intitule « Redevances pour concessions, brevets, licences » — incohérent avec `prompts.py` qui donne la bonne définition). Harmoniser avec `ACCOUNT_LABELS` backend pour éviter 2 référentiels qui divergent (DRY inter-langages : générer pcg.ts depuis le backend via endpoint `/api/v1/accounts`).
3. **[SUGGESTION]** Accessibilité : le bouton d'édition inline du compte n'a pas de `aria-label` distinct par ligne ; `title={tx.libelle}` bon ; prévoir `role="status"` sur le conteneur de classification en cours (annonce screen-reader).
4. **[SUGGESTION]** Monitoring : ajouter `structlog` ou `python-json-logger` pour logs structurés JSON, et un endpoint `/metrics` Prometheus (durées LLM déjà mesurées via `time.perf_counter` mais non exposées).
5. **[SUGGESTION]** `requirements.txt` : versions non pinning (`>=`) → builds non reproductibles ; générer un `requirements.lock` (pip-tools) ; `weasyprint` devrait être un extra optionnel (`.[pdf]`) puisqu'il casse l'install sans libs système.
6. **[SUGGESTION]** Références légales L.123-22 et L.232-26 (code de commerce) absentes du code/templates (vérifié par grep : seules L.151-1, L.225-38, loi 2018-670 apparaissent). Les ajouter dans `pv_ag.html` (délai de dépôt 6 mois — présent) et `bilan.html` (mention obligation conservation L.123-22).

---

## Points positifs vérifiés (non exhaustifs)

- ✅ `.gitignore` correct : `git ls-files` ne contient **aucun** `.env` (seuls les `.env.example` sont commités) ; `backend/dev.db` et `backend/.env` bien ignorés.
- ✅ Aucune injection SQL : `database.py` utilise exclusivement des requêtes paramétrées `?` (aiosqlite) — vérifié ligne à ligne.
- ✅ Pas de `dangerouslySetInnerHTML`, `eval`, `localStorage`/`sessionStorage` dans le frontend (grep exhaustif).
- ✅ Jinja2 `select_autoescape` activé ; seuls les textes LLM passent par `|safe` (avec `_clean_html`) — surface maîtrisée.
- ✅ FEC : 17 colonnes exactes DGFiP, TAB, CRLF, UTF-8 BOM, dates JJMMAAAA, `validate()` évite `.strip()` (commentaire + code conformes, vérifié par exécution : BOM + 16 tabulations OK).
- ✅ Moteur déterministe 100% `Decimal` + `ROUND_HALF_UP`, équilibre D=C contrôlé à l'insertion (`UnbalancedEntryError`).
- ✅ `tsconfig.json` `strict: true`, `reactStrictMode`, types partagés `types/index.ts` miroir des schémas Pydantic (aux écarts près signalés ci-dessus).
- ✅ Upload : taille max configurable, détection encodage multi-charset, aliases de colonnes, `dayfirst` avec repli.
- ✅ Erreurs 500 globales : handler custom qui ne renvoie pas la stack trace (mais cf. CRITIQUE n°1 : le détail applicatif, lui, fuite).

---

## ÉTAPE 5 — PLAN D'ACTION PRIORISÉ

### P0 — Bloquant, AVANT le test end-to-end (≈ 1 journée)

| # | Problème | Fichier(s) |
|---|----------|-----------|
| 1 | Payload `validate` frontend ≠ contrat backend (flux principal muet) | `frontend/src/lib/api.ts`, `backend/app/main.py` + nouveau test |
| 2 | Lignes CSV avec débit+crédit ignorées silencieusement | `accounting_engine.py` |
| 3 | Fuite d'exceptions internes dans `detail` (classify) | `main.py` |
| 4 | Libellés bancaires (données sensibles) logués en INFO | `classifier.py` |
| 5 | `_sanitize_result` laisse passer « Compte 44566 » → 500 en cascade | `llm_client.py`, `accounting_engine.py` |
| 6 | Auth/token sur l'API (ou restriction 127.0.0.1 + doc) | `main.py`, `.env.example` |
| 7 | Date FEC vide livrée sans erreur | `fec_generator.py`, `main.py::export_fec` |

### P1 — Important, AVANT mise en production (≈ 2-3 jours)

| # | Problème | Fichier(s) |
|---|----------|-----------|
| 8 | Event loop bloqué (LLM/pandas/WeasyPrint sync) → `anyio.to_thread` | `main.py` |
| 9 | Timeout SDK Ollama + budget retry global | `llm_client.py` |
| 10 | Read-before-limit sur l'upload + sanitisation filename | `main.py` |
| 11 | Persistance fiable (réhydratation engine, statut persisté) | `main.py`, `models/database.py` |
| 12 | Montants Prisma Float → String/Decimal | `prisma/schema.prisma` |
| 13 | Mapping TVA déductible 44567 vs spec 44566 (+ validation expert-comptable) | `accounting_engine.py` |
| 14 | Règle `MARCHANDISES` qui classe un paiement fournisseur en produit | `classifier.py` |
| 15 | Dockerfile + docker-compose (api/web/ollama) + CI GitHub Actions | nouveaux fichiers |
| 16 | README complet (modèles Ollama, VRAM, endpoints, limites) | `README.md` |
| 17 | Garde CORS `*` + allow_credentials | `main.py` |

### P2 — Améliorations, APRÈS lancement (≈ 1-2 jours étalés)

| # | Problème | Fichier(s) |
|---|----------|-----------|
| 18 | Renommage `aiccounting` → `aicounting` (loggers, package.json) | 9+ fichiers |
| 19 | Nettoyage code mort & constantes magiques | `financial_statements.py`, `prompts.py`, `main.py` |
| 20 | Virtualisation/pagination du tableau + dynamic imports | `ValidationTable.tsx`, `page.tsx` |
| 21 | Cleanup timers toasts + deps useEffect | `use-toast.ts` |
| 22 | `lifespan` au lieu de `on_event`, `/health` honnête, logs structurés JSON | `main.py`, `database.py` |
| 23 | `extra="forbid"` + schéma de validation unique | `main.py` |
| 24 | Référentiel PCG unique (endpoint `/accounts` générant pcg.ts) | backend + frontend |
| 25 | Pins requirements, extras `[pdf]`, références L.123-22/L.232-26 dans templates | `requirements.txt`, templates |

### Tableau récapitulatif

| Priorité | Nb problèmes | Fichiers concernés | Temps estimé |
|----------|-------------|--------------------|--------------|
| **P0 (Bloquant)** | 7 | `frontend/src/lib/api.ts`, `backend/app/main.py`, `accounting_engine.py`, `llm_client.py`, `classifier.py`, `fec_generator.py`, tests | ~1 j |
| **P1 (Important)** | 10 | `main.py`, `llm_client.py`, `models/database.py`, `prisma/schema.prisma`, `accounting_engine.py`, `classifier.py`, Dockerfile/compose/CI (créés), `README.md` | ~2-3 j |
| **P2 (Amélioration)** | 8 | ~15 fichiers (loggers, UI components, hooks, templates, requirements) | ~1-2 j |
| **Total** | **25** | | **4-6 jours** |

---

## Verdict pour le test end-to-end CSV réel

Le projet est architecturalement solide (moteur Decimal impeccable, FEC conforme, git propre, pas d'injection), mais **ne pas lancer le test avant les P0 #1 et #2** — le parcours complet upload → validate → FEC est cassé dans sa forme actuelle (payload mismatch) et produira un FEC incomplet sur les lignes à débit/crédit doubles. Après corrections P0, prévoir un test d'intégration rejouant **exactement** les requêtes du frontend (pas celles des tests actuels).
