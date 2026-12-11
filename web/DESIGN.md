# Design system du site Smart Aviation

Style « professionnel et simple ». Les styles sont dans `src/styles.css`, bloc « thème 3 », placé en dernier pour être prioritaire. Aucune bibliothèque d'interface ni d'animation : tout est en CSS, ce qui permet de couper les animations à un seul endroit.

## Jetons (variables CSS)

| Rôle | Clair | Sombre |
|---|---|---|
| Fond de page / surfaces | `#F8FAFC` / `#FFFFFF` | `#09090B` / `#111318` |
| Bordure (1 px) | `#E2E8F0` | blanc à 8 % |
| Couleur primaire (bleu aviation) | `#1D4ED8` | `#60A5FA` |
| À l'heure / risque faible | émeraude `#10B981` | idem |
| Retardé / risque modéré | ambre `#F59E0B` | idem |
| Annulé / risque élevé | rouge `#EF4444` | idem |
| En vol | bleu `#3B82F6` | idem |

- **Rayons** : 8 px (contrôles), 10 px (cartes), 14 px (cartes de vol).
- **Typographie** : police Inter, embarquée via `@fontsource-variable/inter` : aucun appel à Google Fonts.
- **Chiffres** : chiffres tabulaires (`tabular-nums`) pour les heures et les pourcentages. Police monospace (classe `.code`) pour les numéros de vol et les codes IATA.
- **Statuts** : chaque statut est affiché avec une couleur **et** un libellé, jamais la couleur seule.

## Mouvement

- **Durées** : `--dur-fast` 150 ms, `--dur` 220 ms, `--dur-slow` 300 ms.
- **Courbes** : `--ease-out`, et `--ease-spring` pour un léger ressort.
- **Cascade** : intervalle `--stagger` de 35 ms, plafonné à 14 éléments.
- **Réduction des animations** : avec `prefers-reduced-motion: reduce`, toutes les animations et transitions sont ramenées à 0 et le shimmer des skeletons est coupé.

## Composants (`src/components/ui/`)

| Composant | Rôle |
|---|---|
| `PageTransition` (`motion.tsx`) | Apparition de chaque page : opacité 0 → 1 et 8 px → 0. Appliqué une seule fois dans `App.tsx`. |
| `stagger(i)` (`motion.tsx`) | Style à poser sur un élément `.stagger-item` pour l'effet cascade (tuiles, lignes de tableau, cartes). |
| `useMounted()` (`motion.tsx`) | Anime une valeur depuis 0 au montage (barres, jauge). |
| `Skeleton` (`motion.tsx`) | Zone de chargement avec effet shimmer. |
| `StatusBadge`, `RiskBar`, `riskTone` | Pastille de statut et barre de probabilité animée. Seuils : faible < 30 %, modéré < 60 %, élevé au-delà. |
| `SegmentedTabs` | Onglets avec indicateur glissant ; navigation avec les flèches du clavier. |
| `FlightCard`, `FlightCardSkeleton` | Carte d'un vol : trajectoire CMN → destination (l'avion la parcourt au survol), risque, prix, actions. La variante `compact` sert dans l'assistant. |

## Pour ajouter une page

1. Elle s'anime automatiquement : `PageTransition` est appliqué dans `App.tsx`.
2. Pour les listes, ajouter la classe `stagger-item` et `style={stagger(i)}` à chaque élément.
3. Pour le chargement, afficher des `<Skeleton>` à la place d'un texte « Chargement… ».
4. Pour un statut, utiliser `StatusBadge` : ne pas créer de nouvelle couleur.
