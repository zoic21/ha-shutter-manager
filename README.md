# Shutter Manager

Pilotage local des volets positionnables dans Home Assistant, par règles et par
protection solaire. Sans consigne, chaque volet garde sa position.

La version de développement se configure en YAML et fonctionne sans installer
Climate Manager. Le [suivi des jalons](JALONS.md) détaille les fonctions
disponibles sur `dev` et les prochaines étapes proposées.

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

Ajouter chaque volet sous sa propre clé `cover.*`. Pour activer le solaire,
renseigner ensemble `temperature` (sonde en °C) et `sunlight` (capteur binaire
de soleil direct). La position du soleil provient de `sun.sun`. Un volet peut
aussi fonctionner uniquement avec les règles, sans ces deux capteurs.
Il doit fournir `current_position` et accepter `cover.set_cover_position`.

**Par défaut, aucun mouvement.** Après les 60 secondes de démarrage, lancer
`shutter_manager.status` dans les outils de développement. En observation, la
cible indique ce que le gestionnaire propose à cet instant. Il ne simule ni la
confirmation du moteur ni la possession d’une protection déclenchée ailleurs.
Une protection déjà en place ne donne donc pas lieu à une réouverture simulée.

Pour piloter un premier volet, désactiver les anciens automatismes concernés, passer
`observe_only` à `false` pour ce volet et redémarrer. Les commandes directes
d’autres automatisations restent indépendantes. Conserver les scénarios
d’urgence séparés. Le gestionnaire ne peut pas bloquer un ordre envoyé directement
au volet par une autre intégration.

## Règles communes et individuelles

Dans cet exemple, en l’absence des occupants, la cuisine passe à 20 % et le
bureau se ferme 30 minutes après le coucher du soleil. Si un invité occupe le
bureau, la règle individuelle y suspend le pilotage. La cuisine reste gérée.
Les deux volets sont en observation par défaut.

```yaml
shutter_manager:
  common_rules:
    - name: Soir en absence
      conditions:
        - condition: state
          entity_id: input_select.mode_maison
          state: "Absent"
        - condition: sun
          after: sunset
          after_offset: "00:30:00"
      targets:
        cover.cuisine: 20
        cover.bureau: close

  cover.cuisine:
    temperature: sensor.temperature_interieure
    sunlight: binary_sensor.soleil_direct
    contacts: [binary_sensor.fenetre_cuisine]

  cover.bureau:
    contacts: [binary_sensor.fenetre_bureau]
    rules:
      - name: Invité dans le bureau
        conditions:
          - condition: state
            entity_id: input_boolean.invite_bureau
            state: "on"
        target: pause
        required: true
        deactivation: 5
```

Le moteur lit les règles dans l’ordre du YAML. Il prend la première consigne
individuelle applicable, puis à défaut la première consigne commune qui cible
ce volet. En dernier recours, il évalue la protection solaire si elle est
configurée. Un volet ajouté ultérieurement ne reçoit une consigne commune
qu’une fois ajouté à `targets`.

| Cible | Effet |
|---|---|
| `open`, `close` ou entier de 0 à 100 | Ouvrir à 100 %, fermer à 0 % ou choisir un pourcentage d’ouverture. |
| `pause` | Suspendre les consignes suivantes et le solaire tant que la règle s’applique. |
| `block_close` | Continuer la recherche, en interdisant toute descente demandée par les règles suivantes ou par le solaire. Une remontée reste possible. |

Les règles fonctionnent toute l’année. Elles s’appliquent tant que leurs
conditions sont vraies, y compris au démarrage. À la fin d’une règle, le moteur
réévalue les autres consignes sans restaurer automatiquement la position précédente.
L’inhibition, la pause manuelle, le contrôle des contacts et l’attente de
confirmation du moteur restent prioritaires. Si un état `night` est configuré,
il empêche aussi une règle de remonter le volet tant qu’il est actif ou inconnu.

### Conditions et délais

- `conditions` accepte une condition ou une liste de conditions natives Home
  Assistant. Une liste exige que toutes soient vraies. Les groupes `and`, `or`,
  `not`, les états, seuils, horaires, zones, conditions solaires et modèles Jinja
  utilisent les évaluateurs de Home Assistant. `trigger` nécessite un contexte
  d’automatisation et n’est pas accepté ici.
- `enabled: false` désactive une règle. Une règle activée doit avoir au moins
  une condition active. Une configuration invalide bloque le chargement avant
  toute commande.
- `activation` et `deactivation` sont des minutes entières de 0 à 1440, par défaut
  0. Une transition doit durer tout le délai. Un retour à l’état précédent
  l’annule. Ces délais repartent au chargement. Le `for` d’une condition d’état
  reste géré par Home Assistant.
- Si une entrée explicite manque, même dans un groupe, la règle est ignorée
  sans délai. Avec `required: true`, elle suspend les consignes de priorité
  inférieure et indique `missing_rule_input`. Dans un modèle Jinja, traiter
  explicitement les valeurs inconnues, par exemple avec `has_value()`.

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
| `open_on_contact` | true | En protection solaire, relever le volet de jour en saison si une fenêtre s’ouvre. Pendant un ordre en cours, une ouverture peut aussi inverser la descente hors saison. Désactiver cette option coupe la remontée automatique. |
| `away`, `night`, `inhibit` | aucune | Conditions d’état facultatives, au format de l’exemple. La première choisit la position d’absence. La deuxième réarme le solaire et bloque les remontées par règle. La troisième bloque les nouveaux ordres tant qu’elle est vraie ou inconnue. |
| `manual_duration` | night | Reprise au passage en nuit ou au changement de jour, après un nombre entier de minutes ou à la demande avec `indefinite`. |
| `observe_only` | true | Calcul seul. Le passage en Auto ne désactive jamais cette option. |

## Protection solaire et suivi des mouvements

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
  de position hors ordre en cours suspendent le pilotage automatique. Une nouvelle ouverture
  de fenêtre peut encore relever le volet. Un Stop sur une fenêtre déjà ouverte
  reste respecté. Un arrêt physique sans événement pendant un trajet peut
  seulement être signalé comme non confirmé.
- L’état de suivi est enregistré dans le stockage local de Home Assistant.
  Les événements des capteurs et les échéances réveillent uniquement les volets concernés.

## Actions administrateur

`shutter_manager.status` retourne par volet le motif (`source`), la cible, la
position lue, le nom de la règle retenue (`rule`) et sa portée (`scope` vaut
`individual` ou `common`), les indicateurs `protected`, `pending`, `manual`, `observe_only`
et la prochaine échéance éventuelle (`wake`, temps Unix en secondes).
Les changements de capteur sont pris en compte même sans échéance.

```yaml
action: shutter_manager.set_auto
data:
  cover: cover.cuisine
  enabled: true
```

Une valeur `false` suspend les règles et le solaire pour la durée configurée.
Une valeur `true` réévalue le volet après une pause ou un défaut.

## Développement

Python 3.14, depuis la racine du dépôt.

```sh
python -m pip install -r requirements-test.txt
ruff check .
ruff format --check .
python -m pytest -q
```

La compilation des conditions, les abonnements aux changements d’état, les
échéances et les tests d’intégration sont adaptés de
[Climate Manager](https://github.com/zoic21/ha-climate-manager/tree/4fdfd4c219eeaaf8f0562eb1e5bb877650a09a3f)
sous licence MIT. Les tests démarrent Home Assistant dans un dossier temporaire
et enregistrent les commandes sur des volets simulés.
