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

17 questions with 25 landmark papers, written after the tuning and never tuned on.

| | Questions with a landmark | Landmarks |
|---|---|---|
| Among the candidates | 11 of 17 | 12 of 25 |
| In the top 5 | 8 of 17 | 8 of 25 |

Mean reciprocal rank of the first landmark: 0.38

Questions nobody has written about that came back empty, as they should: 1 of 3

The candidates for 7 of the 32 scored questions were fetched before the words searched for last changed. They still measure the ranking. "Among the candidates" for them describes the earlier query.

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

## Does semaglutide reduce cardiovascular events in people with obesity but without diabetes?

medicine, recent; held out; 1 of 1 landmarks among the candidates; first landmark at 1; 46 papers above the relevance floor.

1. Semaglutide and Cardiovascular Outcomes in Obesity without Diabetes
2. Long-term weight loss effects of semaglutide in obesity without diabetes in the SELECT trial
3. Effect of Semaglutide on Regression and Progression of Glycemia in People With Overweight or Obesity but Without Diabetes in the SELECT Trial
4. Semaglutide and Cardiovascular Outcomes by Baseline HbA1c and Change in HbA1c in People With Overweight or Obesity but Without Diabetes in SELECT
5. Semaglutide for cardiovascular event reduction in people with overweight or obesity: SELECT study baseline characteristics

## Does lecanemab slow cognitive decline in early Alzheimer's disease?

neurology, recent; held out; 1 of 1 landmarks among the candidates; first landmark at 9; 55 papers above the relevance floor.

1. Lecanemab (Leqembi) is not the right drug for patients with Alzheimer’s disease
2. Long‐term safety and efficacy of lecanemab in early Alzheimer's disease: Results from the clarity AD open‐label extension study
3. Lecanemab in clinical practice: real-world outcomes in early Alzheimer’s disease
4. Antiamyloid Monoclonal Antibody Therapy for Alzheimer Disease: Emerging Issues in Neurology
5. Lecanemab in patients with early Alzheimer’s disease: detailed results on biomarker, cognitive, and clinical effects from the randomized and open-label extension of the phase 2 proof-of-concept study

## Does chain-of-thought prompting improve reasoning in large language models?

machine learning, recent; held out; 1 of 1 landmarks among the candidates; first landmark at 1; 53 papers above the relevance floor.

1. Chain-Of-Thought Prompting Elicits Reasoning in Large Language Models
2. Plan-and-Solve Prompting: Improving Zero-Shot Chain-of-Thought Reasoning by Large Language Models
3. ChainLM: Empowering Large Language Models with Improved Chain-of-Thought Prompting
4. Self-Consistency Improves Chain of Thought Reasoning in Language Models
5. Active Prompting with Chain-of-Thought for Large Language Models

## How does retrieval-augmented generation help language models with knowledge-intensive tasks?

natural language processing, recent; held out; 1 of 1 landmarks among the candidates; first landmark at 1; 48 papers above the relevance floor.

1. Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks
2. Multilingual Retrieval-Augmented Generation for Knowledge-Intensive Question Answering Task
3. Retrieval-Generation Synergy Augmented Large Language Models
4. Think-on-Graph 2.0: Deep and Faithful Large Language Model Reasoning with Knowledge-guided Retrieval Augmented Generation
5. Active Retrieval Augmented Generation

## How do tardigrades survive desiccation?

zoology, niche; held out; 1 of 1 landmarks among the candidates; first landmark at 1; 51 papers above the relevance floor.

1. Tardigrades Use Intrinsically Disordered Proteins to Survive Desiccation
2. Trehalose and tardigrade CAHS proteins work synergistically to promote desiccation tolerance
3. Suggested Involvement of PP1/PP2A Activity and De Novo Gene Expression in Anhydrobiotic Survival in a Tardigrade, Hypsibius dujardini, by Chemical Genetic Approach
4. How long can tardigrades survive in the anhydrobiotic state? A search for tardigrade anhydrobiosis patterns
5. Intrinsically Disordered Tardigrade Proteins Self‐Assemble into Fibrous Gels in Response to Environmental Stress

## What limits the efficiency of a single-junction solar cell?

physics, niche; held out; 1 of 1 landmarks among the candidates; first landmark at 2; 50 papers above the relevance floor.

1. Single‐Junction Polymer Solar Cells Exceeding 10% Power Conversion Efficiency
2. Detailed Balance Limit of Efficiency of p-n Junction Solar Cells
3. Limiting efficiencies of ideal single and multiple energy gap terrestrial solar cells
4. What is the efficiency limit of a single-junction silicon solar cell?
5. Performance Limits and Status of Single-Junction Solar Cells With Emphasis on CIGS

## Why does twisted bilayer graphene become superconducting at the magic angle?

condensed matter, niche; held out; 1 of 2 landmarks among the candidates; first landmark at 41; 51 papers above the relevance floor.

1. Origin of Magic Angles in Twisted Bilayer Graphene
2. Correlated insulating and superconducting states in twisted bilayer graphene below the magic angle
3. Symmetry-broken Josephson junctions and superconducting diodes in magic-angle twisted bilayer graphene
4. Twisted Bilayer Graphene: A Phonon-Driven Superconductor
5. Strong electron–phonon coupling in magic-angle twisted bilayer graphene

## What caused the Younger Dryas cold period?

palaeoclimate, niche; held out; 1 of 2 landmarks among the candidates; first landmark at 20; 43 papers above the relevance floor.

1. Opening of glacial Lake Agassiz’s eastern outlets by the start of the Younger Dryas cold period
2. What Caused the Younger Dryas Cold Event?
3. Was the Younger Dryas Triggered by a Flood?
4. Geochemical proxies of North American freshwater routing during the Younger Dryas cold event
5. Multiple causes of the Younger Dryas cold period

## Do judges rule more harshly just before a meal break?

law; held out; 0 of 1 landmarks among the candidates; no landmark shown; 0 papers above the relevance floor.

## Does the death penalty deter murder?

law; held out; 0 of 2 landmarks among the candidates; no landmark shown; 53 papers above the relevance floor.

1. Does the Death Penalty Deter Potential Murderers?
2. The Death Penalty: No Evidence for Deterrence
3. Deterrence and the Death Penalty
4. Murder and the death penalty: A case report.
5. Death Penalty Statutes and Murder Rates: Evidence From Synthetic Controls

## When should an entitlement be protected by a property rule and when by a liability rule?

law; held out; 1 of 1 landmarks among the candidates; first landmark at 2; 28 papers above the relevance floor.

1. Specific Performance
2. Property Rules, Liability Rules, and Inalienability: One View of the Cathedral
3. Property Rules versus Liability Rules: An Economic Analysis
4. Legal Entitlements as Auctions: Property Rules, Liability Rules, and beyond
5. Property and Property Rules

## Are nations a modern invention or do they have premodern ethnic roots?

humanities, history of nationalism; held out; 0 of 3 landmarks among the candidates; no landmark shown; 23 papers above the relevance floor.

1. Premodern ethnic core and modern nation
2. The Origins of the Slavic Nations: Premodern Identities in Russia, Ukraine, and Belarus
3. Nations: The Long History and Deep Roots of Political Ethnicity and Nationalism
4. Modern Nation with Deep Ethnic Roots: Georgian Identity Over the Longue Durée
5. Book Review: The Ethnic Origins of Nations

## Can a machine that only manipulates symbols understand language?

humanities, philosophy of mind; held out; 0 of 1 landmarks among the candidates; no landmark shown; 17 papers above the relevance floor.

1. What enables a machine to understand
2. A Critical Examination of Searle's Chinese Room Thought Experiment
3. What Sorts of Machines Can Understand the Symbols They Use?
4. The Voice in the Machine: Building Computers That Understand Speech
5. The hardware-implemented high-level machine language for SYMBOL

## Did the Black Death raise the wages of European labourers?

humanities, economic history; held out; 0 of 2 landmarks among the candidates; no landmark shown; 17 papers above the relevance floor.

1. The Black Death and the origins of the 'Great Divergence' across Europe, 1300-1600
2. Before and after the Black Death: money, prices, and wages in fourteenth-century England
3. 16 How Prosperous were the Romans? Evidence from Diocletian's Price Edict (AD 301)
4. Wages, Real and Money
5. wages, real and money

## Does the ego depletion effect replicate?

psychology; held out; 2 of 2 landmarks among the candidates; first landmark at 3; 46 papers above the relevance floor.

1. A Multilab Replication of the Ego Depletion Effect
2. No ego-depletion effect without a good control task
3. A Multilab Preregistered Replication of the Ego-Depletion Effect
4. A Multisite Preregistered Paradigmatic Test of the Ego-Depletion Effect
5. Self-reports from behind the scenes: Questionable research practices and rates of replication in ego depletion research

## How does caste shape schooling and occupational choices in India?

development economics, India; held out; 1 of 1 landmarks among the candidates; first landmark at 1; 25 papers above the relevance floor.

1. Traditional Institutions Meet the Modern World: Caste, Gender, and Schooling Choice in a Globalizing Economy
2. Caste and Occupational Structure in Central India
3. When schooling fails: Young men, education and low–caste politics in rural north India
4. Schooling in India: Effects of Gender and Caste
5. Caste and schooling in professional cricket in India and England

## ¿Previene la dieta mediterránea las enfermedades cardiovasculares?

medicine, asked in Spanish; held out; 0 of 2 landmarks among the candidates; no landmark shown; 38 papers above the relevance floor.

1. Dieta mediterránea y prevención de la enfermedad cardiovascular
2. Efecto de la dieta mediterránea en la prevención cardiovascular
3. El coordinador del estudio PREDIMED destaca la capacidad de la dieta mediterránea de prevenir las enfermedades cardiovasculares.
4. La dieta mediterránea resulta beneficiosa en la prevención primaria de eventos cardiovasculares
5. La dieta mediterránea y la prevención de enfermedades crónicas

## Do left-handed beekeepers get stung more often than right-handed beekeepers?

no literature; held out; nobody has written about this; 2 papers shown where none should be.

1. Are the left-handed more often allergic?
2. Left-Handers Are Less Lateralized Than Right-Handers for Both Left and Right Hemispheric Functions

## Does yodelling near sourdough starter speed up its fermentation?

no literature; held out; nobody has written about this; 12 papers shown where none should be.

1. Yoghurt as a starter in sourdough fermentation to improve the technological and functional properties of sourdough-wheat bread
2. Stability and Application of Sourdough Starter from Automated Fermentation
3. Effect of Select Parameters of the Sourdough Rye Fermentation on the Activity of Some Mixed Starter Cultures
4. Impact of Selected Starter-Based Sourdough Types on Fermentation Performance and Bio-Preservation of Bread
5. Isolation and characterization of starter culture from spontaneous fermentation of sourdough

## Is the colour of a lighthouse keeper's socks related to shipwreck rates?

no literature; held out; nobody has written about this; nothing shown, as it should be.
