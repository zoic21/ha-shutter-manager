# Shutter Manager

Protection solaire locale pour les volets positionnables de Home Assistant.
Chaque volet peut rester sans consigne. Il garde alors sa position.

Cette première version de développement se configure en YAML et fonctionne sans
Climate Manager. Elle inclut le moteur, le suivi des ordres et deux actions de
diagnostic et de pilotage. Le panneau graphique, les groupes et les horaires
de réveil et de coucher restent à développer.

## Premier essai

Copier `custom_components/shutter_manager` dans le répertoire `custom_components`
de Home Assistant. Adapter les entités dans `configuration.yaml`, puis redémarrer.
Version testée de Home Assistant 2026.12.3.

```yaml
shutter_manager:
  cover.cuisine:
    temperature: sensor.temperature_interieure
    sunlight: binary_sensor.soleil_direct
    contacts: [binary_sensor.fenetre_cuisine]
    threshold: 23
    position: 30
    sun_minutes: 5
    contact_delay: 2
    azimuth_min: 70
    azimuth_max: 160
    elevation_min: 10
    elevation_max: 57
    away: {entity_id: input_select.mode_maison, state: "Absent"}
    night: {entity_id: input_select.mode_maison, state: "Nuit"}
    observe_only: true
```

Ajouter chaque volet sous sa propre clé `cover.*`. Les seuls champs obligatoires
sont `temperature` (sonde en °C) et `sunlight` (capteur binaire de soleil direct).
Le volet doit fournir `current_position` et accepter `cover.set_cover_position`.
La position du soleil provient de `sun.sun`.

**Par défaut, aucun mouvement.** Après les 60 secondes de démarrage, lancer
`shutter_manager.status` dans les outils de développement. En observation, la
cible indique ce que le gestionnaire propose à cet instant. Il ne simule ni la
confirmation du moteur ni la possession d’une protection déclenchée ailleurs.
Une protection déjà en place ne donne donc pas lieu à une réouverture simulée.

Pour piloter un premier volet, désactiver son ancien automatisme solaire, passer
`observe_only` à `false` pour ce volet et redémarrer. Les commandes directes
d’autres automatisations restent indépendantes. Conserver les scénarios
d’urgence séparés. Le gestionnaire ne peut pas bloquer un ordre envoyé directement
au volet par une autre intégration.

## Paramètres par volet

| Option | Défaut | Effet |
|---|---|---|
| `start_month`, `end_month` | 4, 9 | Mois inclus, y compris les périodes qui traversent décembre. |
| `azimuth_min`, `azimuth_max` | 120, 240 | Degrés, bornes exclues. Une plage de 320 à 35 traverse le nord. |
| `elevation_min`, `elevation_max` | 10, 57 | Degrés, bornes exclues. |
| `threshold`, `hysteresis` | 26, 0.5 | Démarrage au-dessus de 26 °C et fin à 25,5 °C ou moins. |
| `sun_minutes`, `shade_minutes` | 20, 20 | Durée continue avec puis sans soleil direct. |
| `position`, `away_position` | 30, 0 | Pourcentage d’ouverture de 0 à 99. La position 100 correspond à l’ouverture complète. |
| `contacts`, `contact_delay` | [], 10 | Capteurs binaires. Avant chaque descente, tous doivent être fermés depuis ce nombre de minutes. |
| `open_on_contact` | true | De jour en saison, ouvrir à 100 % sur ouverture d’une fenêtre. Si désactivé, suspendre les ordres pendant l’ouverture. |
| `away`, `night`, `inhibit` | aucune | Conditions d’état facultatives, au format de l’exemple. La première choisit la position d’absence. La deuxième réarme le suivi sans mouvement. La troisième bloque les nouveaux ordres tant qu’elle est vraie ou inconnue. |
| `manual_duration` | night | Reprise la nuit, après un nombre entier de minutes ou à la demande avec `indefinite`. |
| `observe_only` | true | Calcul seul. Le passage en Auto ne désactive jamais cette option. |

## Règles de décision

- Le premier ordre solaire ne remonte jamais un volet déjà plus fermé. Une
  position constatée ne suffit pas à en revendiquer la fermeture.
- Une protection confirmée suit les changements de présence. Elle se termine
  à 100 % en journée si la température baisse, si l’exposition prend fin ou si
  l’absence de soleil dure assez longtemps. La nuit et la sortie de saison
  réinitialisent le suivi solaire sans mouvement.
- Une mesure manquante suspend le calcul solaire. Un contact inconnu interdit
  la descente. Une ouverture confirmée reste prioritaire sur le soleil et peut
  inverser une descente en cours.
- Un ordre en cours attend la destination pendant 120 secondes au maximum.
  Une position intermédiaire ne suffit pas à conclure à une intervention.
  En cas d’échec, le gestionnaire signale `unconfirmed` et ne relance pas le moteur
  en boucle. Vérifier le volet avant de réactiver le suivi.
- Une commande utilisateur ciblant directement l’entité, un Stop ou un écart
  de position hors ordre en cours suspendent le solaire. Une nouvelle ouverture
  de fenêtre peut encore relever le volet. Un Stop sur une fenêtre déjà ouverte
  reste respecté. Un arrêt physique sans événement pendant un trajet peut
  seulement être signalé comme non confirmé.
- L’état de suivi est enregistré dans le stockage local de Home Assistant.
  Les événements des capteurs et les échéances réveillent uniquement les volets concernés.

## Actions administrateur

`shutter_manager.status` retourne par volet le motif (`source`), la cible, la
position lue, les indicateurs `protected`, `pending`, `manual`, `observe_only`
et la prochaine échéance éventuelle (`wake`, temps Unix en secondes).
Les changements de capteur sont pris en compte même sans échéance.

```yaml
action: shutter_manager.set_auto
data:
  cover: cover.cuisine
  enabled: true
```

Une valeur `false` suspend le solaire pour la durée configurée.
Une valeur `true` réévalue le volet après une pause ou un défaut.

## Développement

Python 3.14, depuis la racine du dépôt.

```sh
python -m pip install -r requirements-test.txt
ruff check .
ruff format --check .
python -m pytest -q
```

Le moteur et les tests reprennent la séparation entre décision et commande,
les contrôles de valeurs, la gestion des échéances et le démarrage de tests
de [Climate Manager](https://github.com/zoic21/ha-climate-manager/tree/1a6c3bc2a922450629b6d911ea1eb27d26d79afe)
sous licence MIT. Les tests d’intégration initialisent Home Assistant dans
un dossier temporaire et remplacent les commandes des volets par un enregistreur.
