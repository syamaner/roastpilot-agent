# Can first-crack temperature be predicted from RoR and temperature? (3 Dec 2026)

Question: the D239 anchor forecasts the time until the bean probe reaches a first-crack (FC) temperature, 180 °C by default or the profile's `first_crack_bean_temp_c`. Can that temperature itself be predicted per roast from rate of rise (RoR), bean temperature (BT) and environment temperature (ET), instead of being fixed?

Short answer: not from RoR and temperature on this machine. Nothing measurable before first crack beats a constant. The bean is the strongest predictor we have, and the published literature has no model to borrow.

## Data

- 47 Artisan `.alog` roasts from the operator's Hottop 2K+ (Jun 2024 to Oct 2025, 200 g, many origins), read-only from iCloud `roasting/`. FC was marked by ear in Artisan. Full BT/ET curves at about 1 Hz.
- For comparison, the agent's own winter roasts on the Pi (operator-marked FC): 28 Nov and 29 Nov Brazil, 2 Dec and 3 Dec Taiwan Nantou.
- Script: `fc_temp_study.py` (kept in the session scratchpad, not committed; roast data stays out of the repo). Leave-one-out (LOO) linear regression, error in °C.

FC BT across the 47: median 178.0 °C, mean 177.6, SD 3.9, range 168.3 to 184.3.

## Results

### Causal features (known before first crack) add nothing

| Model | LOO mean abs error | LOO median abs error |
|---|---|---|
| Constant (median of the other roasts) | 3.09 °C | 2.00 °C |
| RoR at BT 170 °C | 3.10 | 2.18 |
| Time from charge to BT 170 °C | 3.11 | 2.54 |
| ET at BT 170 °C | 3.20 | 2.61 |
| Drying time | 3.11 | 2.47 |
| Charge ET | 3.12 | 2.41 |
| Best pair (time to 170 + charge ET) | 3.09 | 2.39 |

Pearson r with FC BT for these features is 0.20 or less.

### What does correlate, and why most of it cannot be used

| Feature | r | Usable before FC? |
|---|---|---|
| BT 120 s before FC | 0.93 | No: needs the FC time (it is FC BT minus two minutes of RoR) |
| ET at FC | 0.73 | Only as a forecast; 0.72 °C of FC BT per °C of ET |
| ET 120 s before FC | 0.66 | No: needs the FC time |
| Time from charge to FC | 0.54 | No; about +2.1 °C per extra minute |
| Mean RoR, turning point to FC | -0.41 | No; slower roasts cracked hotter, about -2 °C per °C/min |
| RoR in the 30 s before FC | 0.27 | No; +0.78 °C per °C/min, weak |

The usable signal is that longer, slower roasts with a hotter environment at the end read a higher FC BT. That fits the probe reading a mix of bean and air rather than the bean core. But none of it is known early enough to set the anchor.

### The bean predicts it best

- Origins roasted more than once (19 roasts across 7 origins): each roast sat within a median of 1.0 °C of its origin's median.
- LOO using the median of the same origin's other roasts: mean abs error 2.47 °C, median 1.50 °C on those 19, against 3.09 / 2.00 for the constant. Brazil (4 roasts) spanned 176.7 to 177.3 °C; Alishan (3) 172 to 174 °C.

### The agent era reads higher than the Artisan era

| Bean | Artisan FC BT | Agent FC BT (operator mark) |
|---|---|---|
| Taiwan Nantou | 173.3, 172.7 | 183, 183 |
| Brazil Santos | 176.7 to 177.3 | 181 to 182 |

The 3 Dec audio model's onset was at BT 181 °C, so marking lag explains about 2 °C of the Taiwan gap at most. The agent era charges into a much hotter drum (charge BT about 172 °C and ET about 230 °C, against Artisan medians of 127 / 160 °C) and runs ET at FC around 228 °C against an Artisan median of 223 °C. With the Artisan slope of 0.72 °C per °C of ET, that accounts for roughly 4 to 5 °C. Unexplained remainder: about 3 to 5 °C. The Artisan and agent eras also differ in bean lot and reading path (Artisan's Hottop driver vs coffee-roaster-mcp), which this data cannot separate.

Consequence: FC temperature is specific to the machine and roasting style as well as the bean. The Artisan per-origin values do not transfer to the agent as-is.

## Literature (background agent survey, sources below)

- No published model, academic or practitioner, predicts FC temperature from RoR, heat, airflow or bean properties. Commercial tools predict FC time: Cropster's first-crack prediction is a proprietary time window; Artisan projects RoR to a user-supplied FC temperature, the same structure as D239. Roest, IKAWA and Probat detect FC acoustically.
- Mechanism: pressure from water vapour and CO2 against cell-wall strength; the exact trigger is not settled (Fadai et al., Oxford). Nobody quantifies how heating rate or moisture shifts the crack temperature.
- Probes: Hoos (Daily Coffee News, 2019) shows probe size and placement change readings substantially, and that a thin probe likely reads above the bean while heat is applied. Probe lag and the surface/core gradient push the RoR effect in opposite directions, so even its sign is not established in the literature.
- Scott Rao: says his own FC may read about 190 °C, and that the same point can read about 5 °C apart on another machine because of probe calibration and environment temperature. No method for predicting FC temperature was found in his blog; his book was not checked.
- Bean properties (density, process, decaf, moisture, altitude): qualitative claims only, no numbers.

## Recommendations

1. Do not build an RoR/temperature regression for FC temperature. On 47 roasts it does not beat a constant, and the literature offers no model.
2. Learn FC temperature per bean from the agent's own roasts. After each roast, record the observed FC BT, preferably at the audio model's onset rather than the operator mark, and use the bean's running median as its `first_crack_bean_temp_c` once it has two roasts (180 °C default before that). The plumbing already exists (`controller.py:8664`).
3. Do not seed it from the Artisan logs: they read 4 to 10 °C lower for the same origins.
4. Keep the re-anchor on observed first crack (`reanchor_threshold_seconds` 30 s). It is the only in-roast correction, and it should use the model onset, which on 3 Dec came 17 s before the operator mark.
5. Optional study: log ET at FC per roast. If the ET effect holds on the agent's own data, a forecast of ET at FC could refine the per-bean value by a degree or two. Two winter roasts per bean are not enough to test that yet.

## Sources

- Schenker et al. 2000: https://agris.fao.org/search/en/records/65e012417c7033e84bf0075e
- Fadai et al.: https://ora.ox.ac.uk/objects/uuid:c2433f0b-fc40-4d7c-a207-5453349f6f91
- Smrke et al. 2017: https://digitalcollection.zhaw.ch/bitstream/11475/12175/2/2017_Smrke-etal_Roasted-coffe-degassing-time-resolved-gravimetry.pdf
- Wilson 2014, roasting acoustics: https://pubs.aip.org/asa/jasa/article/135/6/EL265/607104/Coffee-roasting-acoustics
- Hoos 2019, thermocouple limits: https://dailycoffeenews.com/2019/07/09/our-world-through-a-keyhole-understanding-the-limitations-of-thermocouple-readings
- Kornman 2017, water activity: https://dailycoffeenews.com/2017/11/22/the-relationship-between-water-activity-and-the-maillard-reaction-in-roasting
- Rao, roasting fundamentals: https://www.scottrao.com/blog/2020/3/29/coffee-roasting-fundamentals
- Cropster first-crack prediction: https://www.cropster.com/news/article/the-next-big-thing-in-roasting-ai-is-here-first-crack-prediction/
- Barista Hustle (Abbott): https://www.baristahustle.com/?p=422004
- Yergenson, University of Idaho thesis: https://objects.lib.uidaho.edu/etd/pdf/Yergenson_idaho_0089N_11534.pdf

Not read: Geiger 2005, Bottazzi, Baggenstoss's moisture chapter, and Rao's and Hoos's books. Forum material is from search snippets only.
