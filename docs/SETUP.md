# Setup

## 1. Install
```bash
cd mars-seo-bot
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

Smoke test (no creds needed):
```bash
python main.py keywords && python main.py briefs && python main.py dashboard
open dashboard/index.html
```

## 2. Configure the brand
Everything brand-specific lives in `config/`:
- `config/mars-men.yaml` — domain, key URLs, competitors, KPIs, targets, cadence,
  citable studies, compliance rules, and the `integrations` block (IDs/keys).
- `config/keywords.yaml` — the keyword universe + per-keyword LLM prompts.
- `config/brand_terms.txt` — brand variants for the branded/non-branded GSC split.

## 3. Connect data sources (all optional — the bot degrades gracefully)

### GA4 + Google Search Console (for `python main.py report`)
1. Create a Google Cloud **service account**; download its JSON key.
2. Enable **Google Analytics Data API** and **Search Console API** on the project.
3. Grant the service-account email:
   - GA4 → Admin → Property Access Management → **Viewer**.
   - Search Console → Settings → Users and permissions → **Full** (or Restricted).
4. Set credentials via **either**:
   - `export GOOGLE_APPLICATION_CREDENTIALS=/path/to/key.json`, or
   - `export GOOGLE_SA_JSON='{...inline json...}'`
5. In `config/mars-men.yaml` set `integrations.ga4_property_id` (numeric).
   `gsc_site_url` is already set.

### AI-visibility providers (for `python main.py ai-visibility`)
Set any of these (more = better cross-model coverage). Perplexity and Claude
actually search the live web:
```bash
export ANTHROPIC_API_KEY=...     # Claude w/ web search
export PERPLEXITY_API_KEY=...    # Perplexity sonar (web + citations)
export OPENAI_API_KEY=...        # optional
```
**No keys?** The scan still works — it emits `data/ai_visibility_manifest.json` and
the **seo-ai-visibility** skill fills it using Claude's own WebSearch tool. Free.

### PageSpeed (optional, removes CWV rate limits)
`export PAGESPEED_API_KEY=...` (or `integrations.pagespeed_api_key`).

### Ahrefs (optional — else DR/referring-domains are filled manually)
`export AHREFS_API_KEY=...` (or `integrations.ahrefs_api_key`).

### Delivery (optional)
Slack + Notion are handled by the Claude agent via their MCP connectors when a
skill runs — set `integrations.slack_channel` / `notion_content_db` for defaults.

## 4. Run
See the README "Commands" table. Start with `python main.py all`.
