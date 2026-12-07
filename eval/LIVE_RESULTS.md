# Live search evaluation

From the candidates stored in eval/live_pools/. Regenerate with `python -m papertrail.evaluate_live --write`.

## The questions the search was tuned on

12 questions from different fields, 23 landmark papers. The ranking was adjusted while looking at these, so they flatter it.

| | Questions with a landmark | Landmarks |
|---|---|---|
| Among the candidates | 7 of 12 | 13 of 23 |
| In the top 5 | 5 of 12 | 5 of 23 |

Mean reciprocal rank of the first landmark: 0.29

## Held-out questions

Not yet fetched, so not scored: 20 questions. `python -m papertrail.evaluate_live --fetch-missing` asks OpenAlex for them, two requests a question.

The candidates for 7 of the 12 scored questions were fetched before the words searched for last changed. They still measure the ranking. "Among the candidates" for them describes the earlier query.

## Does tranexamic acid reduce mortality in bleeding trauma patients?

medicine; 2 of 2 landmarks among the candidates; first landmark at 11; 49 papers above the relevance floor.

1. The current place of tranexamic acid in the management of bleeding
2. Mechanism of action of tranexamic acid in bleeding trauma patients: an exploratory analysis of data from the CRASH-2 trial
3. Tranexamic acid in bleeding trauma patients: an exploration of benefits and harms
4. Tranexamic acid: less bleeding and less thrombosis?
5. Effect of tranexamic acid in traumatic brain injury: a nested randomised, placebo controlled trial (CRASH-2 Intracranial Bleeding Study)

## What role did the printing press play in the spread of the Protestant Reformation?

history; 1 of 2 landmarks among the candidates; first landmark at 1; 18 papers above the relevance floor.

1. Printing and Protestants: An Empirical Test of the Role of Printing in the Reformation
2. Printing and the Growth of a Protestant Movement in Germany from 1517 to 1524
3. Freedom of the Press? Catholic censorship during the Counter Reformation
4. The Pulpit and the Press in Reformation Italy
5. The Protestant Reformation

## Is there a critical period for second language acquisition?

linguistics; 3 of 3 landmarks among the candidates; first landmark at 4; 46 papers above the relevance floor.

1. The Critical Period for Language Acquisition: Evidence from Second Language Learning
2. Second Language Acquisition and the Critical Period Hypothesis
3. Critical Evidence: A Test of the Critical-Period Hypothesis for Second-Language Acquisition
4. A critical period for second language acquisition: Evidence from 2/3 million English speakers
5. The Critical Period Hypothesis in Second Language Acquisition: A Statistical Critique and a Reanalysis

## What is the mechanism of transmetalation in the Suzuki-Miyaura cross-coupling reaction?

chemistry; 3 of 3 landmarks among the candidates; first landmark at 2; 52 papers above the relevance floor.

1. Potassium Trimethylsilanolate-Promoted, Anhydrous Suzuki–Miyaura Cross-Coupling Reaction Proceeds via the “Boronate Mechanism”: Evidence for the Alternative Fork in the Trail
2. Transmetalation in the Suzuki–Miyaura Coupling: The Fork in the Trail
3. Selection of boron reagents for Suzuki–Miyaura coupling
4. Lewis acid-mediated Suzuki–Miyaura cross-coupling reaction
5. The Transmetalation Process in Suzuki–Miyaura Reactions: Calculations Indicate Lower Barrier via Boronate Intermediate

## How much is the Atlantic meridional overturning circulation projected to weaken this century?

climate; 1 of 1 landmarks among the candidates; first landmark at 1; 47 papers above the relevance floor.

1. CMIP6 Models Predict Significant 21st Century Decline of the Atlantic Meridional Overturning Circulation
2. Observational constraints imply limited future Atlantic meridional overturning circulation weakening
3. Continued Atlantic overturning circulation even under climate extremes
4. How Much More Global Warming and Sea Level Rise?
5. Shutdown of northern Atlantic overturning after 2100 following deep mixing collapse in CMIP6 projections

## Does growing up in a high-poverty neighborhood reduce children's later earnings?

economics; 0 of 2 landmarks among the candidates; no landmark shown; 15 papers above the relevance floor.

1. The Influence of Neighborhood Poverty During Childhood on Fertility, Education, and Earnings Outcomes
2. Instability versus quality: Residential mobility, neighborhood poverty, and children’s self-regulation.
3. BEYOND THE STREET CORNER: THE HIDDEN DIVERSITY OF HIGH-POVERTY NEIGHBORHOODS
4. Is neighborhood poverty harmful to every child? Neighborhood poverty, family poverty, and behavioral problems among young children
5. Migration Patterns and the Growth of High‐Poverty Neighborhoods, 1970‐‐1990

## How does compaction cause write stalls in LSM-tree key-value stores?

computer systems; 0 of 2 landmarks among the candidates; no landmark shown; 53 papers above the relevance floor.

1. TriangleKV: Reducing Write Stalls and Write Amplification in LSM-Tree Based KV Stores With Triangle Container in NVM
2. HFLSM: A Hybrid Flattened LSM-Tree for Write-Efficient Key-Value Stores
3. BL-Tree: The Best of Both Worlds by Combining B+- Tree on Top and LSM - Tree on Bottom
4. Coordinating Compaction Between LSM-Tree Based Key-Value Stores for Edge Federation
5. ServerlessLSM: Fast RDMA-Codesigned Disaggregated Compaction for Elastic Serverless LSM-Tree Key-Value Store

## Does the gut microbiome influence depression?

neuroscience; 2 of 2 landmarks among the candidates; first landmark at 12; 49 papers above the relevance floor.

1. The role of inflammation and the gut microbiome in depression and anxiety
2. Gut Microbiome and Depression: How Microbes Affect the Way We Think
3. Gut–brain axis: how the microbiome influences anxiety and depression
4. Gut microbiome-gut brain axis-depression: interconnection
5. The gut microbiome and diet in psychiatry: focus on depression

## How did the hukou system affect rural-urban migration and inequality in China?

sociology; 1 of 1 landmarks among the candidates; first landmark at 2; 58 papers above the relevance floor.

1. Discrimination against Rural-to-Urban Migrants: The Role of the Hukou System in China
2. The Hukou System and Rural-Urban Migration in China: Processes and Changes
3. Hukou System Influencing the Structural, Institutional Inequalities in China: The Multifaceted Disadvantages Rural Hukou Holders Face
4. Educational Inequality under China's Rural–Urban Divide: The Hukou System and Return to Education
5. The Inheritance of Inequality: Hukou and Related Barriers to Compulsory Education for China's Migrant Children

## Does raising the minimum wage reduce employment?

labour economics; 0 of 2 landmarks among the candidates; no landmark shown; 47 papers above the relevance floor.

1. Do Minimum Wages Reduce Employment? A Case Study of California, 1987-89
2. Does the UK Minimum Wage Reduce Employment? A Meta‐Regression Analysis
3. Minimum Wages for Ronald McDonald Monopsonies: a Theory of Monopsonistic Competition
4. Why minimum wage hikes may not reduce employment
5. The effect of minimum-wage laws on the distribution of employment: theory and evidence

## How does CRISPR-Cas9 cause off-target mutations?

genetics; 0 of 2 landmarks among the candidates; no landmark shown; 49 papers above the relevance floor.

1. Detection of on-target and off-target mutations generated by CRISPR/Cas9 and other sequence-specific nucleases
2. Deciphering Off-Target Effects in CRISPR-Cas9 through Accelerated Molecular Dynamics
3. Off-target Effects in CRISPR/Cas9-mediated Genome Engineering
4. Off-target predictions in CRISPR-Cas9 gene editing using deep learning
5. Whole-genome sequencing reveals rare off-target mutations in CRISPR/Cas9-edited grapevine

## How did the reintroduction of wolves affect elk and vegetation in Yellowstone?

ecology; 0 of 1 landmarks among the candidates; no landmark shown; 43 papers above the relevance floor.

1. HABITAT SELECTION BY ELK BEFORE AND AFTER WOLF REINTRODUCTION IN YELLOWSTONE NATIONAL PARK
2. Wolves for Yellowstone: dynamics in time and space
3. ELK ALTER HABITAT SELECTION AS AN ANTIPREDATOR RESPONSE TO WOLVES
4. Wolf Reintroduction, Trophic Cascade Dynamics, and Riparian Vegetation Recovery in Yellowstone National Park: A 28-Year Post-Reintroduction Longitudinal Assessment
5. WOLVES INFLUENCE ELK MOVEMENTS: BEHAVIOR SHAPES A TROPHIC CASCADE IN YELLOWSTONE NATIONAL PARK
