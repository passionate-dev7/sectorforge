# SECTORFORGE — Demo Video Script (5:00)

**One-liner:** A CoinMarketCap Strategy Skill that turns category/sector market-cap flows into a backtestable cross-sectional rotation spec the only Track-2 skill mining CMC categories. 


---

### [0:00–0:25] Cold open
*(Screen: the light "sector intelligence" map — capital rotating between CMC categories, ranked bars.)*

"CoinMarketCap tracks the market cap of every *sector* — DeFi, AI, RWA, memes, gaming. When capital floods into a sector, the strongest tokens in it run. 

SectorForge is the only skill in this hackathon that reads those category flows and turns them into a rotation strategy."

### [0:25–1:00] The problem — why I'm building it
"Single-token signals miss the forest. Capital rotates between *themes* before it picks winners inside them. CoinMarketCap exposes category-level market caps and breadth — a clean, structural signal — and nobody was using it for rotation. It's whitespace. So I built the skill that detects the winning sector first, then picks tokens inside it."

### [1:00–1:45] What it is — the core insight
"SectorForge scores each sector by the rate-of-change of its market cap, cross-sectionally z-scored, plus breadth — how many tokens in the sector are advancing — confirmed by trending narratives. It rotates into the top eligible BNB-Chain tokens of the leading sector and rotates out when the sector's share rolls over. It emits a backtestable StrategySpec and validates it walk-forward. Sector rotation, adapted to crypto, authored as an LLM Skill."

### [1:45–3:15] How it works + features
*(Screen: walk the report — sector ranking with ROC scores, the ensemble, the spec.)*

"It calls the CoinMarketCap categories endpoint and the live Agent Hub MCP for trending narratives. The headline feature is a **rolling history collector** — it persists daily category snapshots so the z-scores compute over *real* history instead of a single point. An ensemble fuses cap rate-of-change, breadth, and narrative confirmation into a weighted score with confidence tiers. It selects the top sectors, maps them to eligible tokens, emits the spec, and runs a walk-forward. There's a live rotation API and a scheduled loop that collects and re-scores every cycle."

### [3:15–4:30] Live demo
*(Screen: run `python -m sectorforge.run`, show the live rankings.)*

"Live run, sixty real CoinMarketCap sectors scored. Today's leaders by capital rate-of-change pop to the top — *(point at the heatmap)* — and it maps them to the eligible BEP-20 tokens inside, emits a real signal, and runs the walk-forward. Because it pairs with our Polymath agent, the same thesis enters both tracks: a live agent in Track 1, this backtestable skill in Track 2. One idea, two submissions."

### [4:30–5:00] Why it wins + close
"SectorForge mines a CoinMarketCap surface no competitor touches, builds real rolling history so the signal is statistically sound, and self-validates. It's the sector-rotation skill the field is missing. SectorForge — rotate with the capital."
