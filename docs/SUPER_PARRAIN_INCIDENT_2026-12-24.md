# Super Parrain — incident du 24 décembre 2026

## Constats

- Tableau utilisateur vérifié après connexion normale : 38 codes datés du 20/12/2026, 08:52 (Paris). Le site affiche explicitement une remontée possible toutes les 24 h. Une sauvegarde de FreePrints sans modifier le contenu a été confirmée le 24/12 à 15:10:30 ; les autres codes étaient encore datés du 20/12 au moment du contrôle.
- Dix exécutions consécutives du workflow ont échoué après les derniers résultats confirmés. Exemple : [51547212641](https://github.com/rararerezeze-cyber/parrainage-bumper/actions/runs/51547212641). Le formulaire est visible, soumis une seule fois, puis la navigation est renvoyée vers le contrôle Cloudflare, avant la lecture des offres. Le compteur global de succès est resté au 20/12. Un run vert de planification ne prouve pas une remontée.
- L'ancien contexte annonçait Chrome 122/123 et Windows/macOS alors que le navigateur installé par GitHub est Chromium 151 sous Linux. Il exposait aussi des Client Hints forcés incohérents. La cause exacte de la décision Cloudflare appartient à la plateforme ; ce constat ne prouve pas qu'un changement du contexte résoudra son contrôle.
- La règle de 24 h était suivie d'un délai supplémentaire aléatoire de 0 à 180 min ; la même cadence GitHub (toutes les 2h) souffrait de retards de plusieurs heures. GitHub [documente les retards au début de l'heure](https://docs.github.com/fr/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule).
- En simulation navigateur réelle, une redirection asynchrone après un enregistrement confirmé pouvait interrompre l'ouverture de la fiche suivante.

## Correctif et limites

- Utiliser pour Super Parrain le contexte Chromium standard, sans User-Agent personnalisé ni masquage de l'automatisation. Une connexion normale par cycle. Un challenge confirmé par la navigation, la réponse HTTP ou l'interstitiel, ou un HTTP 429, arrête l'authentification sans contournement, aucun code ouvert/sauvegardé, journal sans paramètres de challenge.
- Distinguer le dernier succès du dernier essai bloqué : statut AUTH_BLOCKED, zéro remontée si bloqué avant le tableau, prochaine tentative automatique au plus tôt 24 h après l'échec. Pas de relance d'un code envoyé mais non confirmé. Alternatives autorisées : connexion interactive normale et interface officielle ; demander à la plateforme si elle propose une voie d'intégration autorisée.
- Utiliser une page d'édition distincte pour chaque code dans la même session, de manière séquentielle. Vérifier la date par lecture indépendante du tableau après chaque Enregistrer. Un code en délai est ignoré ; ne jamais déduire une remontée d'un clic.
- Éligibilité globale exactement 24h après le dernier succès, sans délai supplémentaire ; ancien fichier de décalage conservé en historique, ignoré en lecture seule. Réveil déplacé à la minute 17, même cadence 2h ; checkout main actualisé après mise en file ; pas d'ancienne preuve affichée comme résultat du passage courant. L'intervalle par code observé sur le site reste la contrainte supérieure. GitHub ne garantit pas une ponctualité absolue.
- Dans Slack : alerte de connexion bloquée et lien direct vers le tableau des codes ; bilan rouge tant que le dernier essai est bloqué. Aucun changement de confidentialité, de contenu ou de règle d'autorisation de sauvegarde.
- Ne pas réessayer un contrôle externe en boucle. Après intervention humaine ou résolution, une seule récupération explicite autorisée, mode `recovery` sur main, contenu inchangé et vérification de chaque date. Si le site bloque toujours la connexion automatisée, arrêter sans chercher de solution de contournement.

Les tests hors ligne n'attestent pas que le service externe autorisera le prochain cycle. Un cycle doit être déclaré réussi seulement après preuve serveur des dates modifiées.
