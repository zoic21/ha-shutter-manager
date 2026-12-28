# Jalons de Shutter Manager

Mise à jour du 28 décembre 2026 · Branche `dev`

Les deux premiers jalons sont disponibles en YAML et testés avec des volets
simulés. Les étapes suivantes sont proposées dans l’ordre de mise en œuvre.
Une case cochée indique une fonction intégrée et testée sur `dev`.

## 1. Moteur et protection solaire

- [x] Décider par volet et conserver la position sans consigne.
- [x] Gérer exposition, saison, température, hystérésis, soleil direct et absence.
- [x] Vérifier les contacts avant chaque descente, respecter le mode manuel et suivre la confirmation des ordres.
- [x] Démarrer en observation et exposer la décision par volet.

[Premier essai](README.md#premier-essai) · [Tests du moteur](tests/test_engine.py)

## 2. Règles communes et individuelles

- [x] Valider et compiler les conditions natives Home Assistant au chargement.
- [x] Cibler plusieurs volets avec des positions différentes et permettre une exception individuelle.
- [x] Départager les règles dans l’ordre individuel, commun, solaire, puis maintien en position.
- [x] Gérer les délais, la pause, le blocage de descente et les entrées indisponibles.
- [x] Afficher le nom et la portée de la règle dans `shutter_manager.status`.
- [x] Vérifier les priorités, les changements de capteur, les horaires et les protections avec Home Assistant.

[Exemple YAML](README.md#règles-communes-et-individuelles) · [Tests d’intégration](tests/test_integration.py) · [Validation](tests/test_validation.py)

## 3. Groupes et commandes ponctuelles

- [ ] Définir des groupes de volets réutilisables et leurs exceptions.
- [ ] Traiter le réveil et le coucher comme des ordres ponctuels indépendants de la présence.
- [ ] Vérifier les horaires relatifs au soleil et le cas des invités. Empêcher le rejeu d’un ordre après redémarrage.

## 4. Interface et diagnostic

- [ ] Afficher les positions, les états Auto et Manuel et les motifs de blocage sur mobile et ordinateur.
- [ ] Permettre l’édition et le réordonnancement des règles avec l’éditeur natif de conditions.
- [ ] Rendre consultable l’historique des décisions et des commandes.

## 5. Validation sur installation réelle

- [ ] Comparer en observation les décisions aux automatismes existants, y compris pour les volets sans solaire.
- [ ] Valider un volet pilote, puis basculer progressivement les autres sans doubler les commandes.
- [ ] Vérifier le retour au pilotage existant et conserver les automatismes d’urgence indépendants.
