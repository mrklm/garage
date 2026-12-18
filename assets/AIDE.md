<p align="center">
  <img src="assets/Logo.png" alt="Garage">
</p>

🚗🔧 GARAGE — Aide & Prise en main 🔧🚗

     🛠️ Bienvenue dans Garage 🛠️ 

💻️

 🚌    🚐    🚕    🚗    🚙    🛻    🚚    🚛   🛺

Garage est un logiciel pour suivre simplement
les informations essentielles de vos véhicules.

 🚜.   🏎️    🏍️    🛵    🚲️   🛴   🛥️    🛩️    🚁

---

🚦 Navigation principale

Garage est organisé en cinq grandes pages :

- Général
- Pleins
- Entretiens
- Graphiques
- Paramètres

La page Paramètres regroupe les réglages et les informations qui ne sont
pas utilisées au quotidien :

- Paramètres > Véhicules
- Paramètres > Entretien
- Paramètres > Préconisations
- Paramètres > Apparence
- Paramètres > Données
- Paramètres > Aide

---

🚦 Premier démarrage (Général)

Lors du premier lancement, il est normal que le message suivant apparaisse :

> Aucun véhicule

La base est vide, et tout est prêt pour commencer 🙂

👉 Ajoutez simplement votre premier véhicule dans Paramètres > Véhicules.

---

🏠 Général

La page Général affiche une carte pour chaque véhicule.

Chaque carte peut présenter :

- la consommation moyenne
- l'état de la batterie, si une tension a été saisie
- le coût estimé des entretiens à prévoir
- les informations principales du véhicule
- le dernier kilométrage connu
- les rappels d'entretien

Le dernier kilométrage n'est pas saisi dans la fiche véhicule.
Il est déterminé automatiquement à partir des pleins et des entretiens
enregistrés.

Chaque carte propose aussi deux actions rapides :

- + Plein
- + Entretien

Ces boutons sélectionnent automatiquement le véhicule de la carte et
ouvrent le formulaire correspondant.

---

🚘 Paramètres > Véhicules

Cette section permet de gérer les véhicules.

Vous pouvez :

- ajouter un véhicule
- modifier ses informations
- supprimer un véhicule
- ajouter ou remplacer sa photo

Les informations disponibles sont :

- nom
- marque
- modèle
- motorisation
- énergie
- année
- immatriculation

Pour ajouter une photo, cliquez sur Ajouter ou Modifier, puis choisissez
une image avec Parcourir.

Les formats PNG, JPG, JPEG et BMP sont acceptés.
Garage conserve ensuite une version adaptée pour l'application.

Quand un véhicule est enregistré, il devient le véhicule actif.

⚠️ La suppression d'un véhicule est définitive.
Les données associées au véhicule sont supprimées avec lui.

---

⛽ Pleins

La page Pleins permet d'enregistrer les pleins de carburant du véhicule
actif.

Pour chaque plein, vous pouvez saisir :

- la date
- le kilométrage
- les litres
- le prix/L
- le total
- le lieu

Si vous laissez le total vide, Garage le calcule automatiquement avec :

litres × prix/L

Vous pouvez aussi modifier ou supprimer un plein déjà enregistré.

Ces données alimentent notamment :

- le dernier kilométrage connu
- la consommation moyenne
- les graphiques de consommation et de prix du carburant

---

🔩 Entretiens

La page Entretiens contient l'historique et la saisie des opérations
réalisées sur le véhicule actif.

Chaque entretien peut inclure :

- une date
- un kilométrage
- une nature d'intervention
- un type d'entretien
- un coût
- la personne ou le garage qui l'a réalisé
- une tension batterie
- un détail

La nature d'intervention permet de distinguer :

- Réparation
- Entretien
- Entretien & Réparation

Vous pouvez ajouter, modifier ou supprimer un entretien.

Les types d'entretien proposés dans le formulaire sont configurés dans
Paramètres > Entretien.

---

🚨 Paramètres > Entretien

Cette section permet de configurer les types d'entretien pour le véhicule
actif.

Pour chaque type, vous pouvez définir :

- un nom
- une fréquence en kilomètres
- une fréquence en mois
- l'activation ou non du rappel

Un type peut utiliser une fréquence kilométrique, une fréquence temporelle,
ou les deux.

Les rappels activés sont affichés sur les cartes de la page Général.

Garage utilise l'historique enregistré pour déterminer si un rappel est :

✅ à jour

❌ en retard

🟠 bientôt à prévoir

La pré-alerte orange apparaît lorsque l'échéance approche.
Le texte du rappel indique dans combien de temps ou dans combien de
kilomètres l'entretien est à prévoir.

---

📋 Paramètres > Préconisations

Cette section permet d'enregistrer les préconisations ou informations
constructeur associées à un véhicule.

Exemples :

- type d'huile moteur
- pression des pneumatiques
- dimensions de pneus
- notes constructeur utiles

Ces préconisations sont des notes libres.
Elles ne remplacent pas les types d'entretien configurés dans
Paramètres > Entretien.

---

📊 Graphiques

La page Graphiques permet de visualiser les données du véhicule actif.

Les graphiques disponibles sont :

- consommation en L/100 km
- prix du litre dans le temps
- coûts des entretiens et réparations

Vous pouvez afficher les trois graphes ensemble ou choisir un graphe
individuel.

Un filtre permet aussi de masquer les consommations anormalement hautes
dans le graphe de consommation.

---

🔐 Données & confidentialité

Garage fonctionne entièrement en local :

- aucune connexion internet requise
- aucune donnée envoyée à un serveur
- aucun compte utilisateur
- open source et gratuit, vous pouvez distribuer ce programme autour de vous

Vos données restent sur votre ordinateur.

Si vous activez la synchronisation entre postes, Garage copie des fichiers
d'échange dans le dossier partagé que vous avez choisi (par exemple sur
votre NAS). Rien n'est envoyé sur Internet par Garage.

---

💾 Paramètres > Données

Cette section permet de gérer les sauvegardes.

Exporter une sauvegarde crée une archive contenant :

- les données Garage
- les photos des véhicules

Importer une sauvegarde remplace les données et les photos actuelles par
celles contenues dans la sauvegarde sélectionnée.

Avant l'importation, Garage crée automatiquement une sauvegarde de sécurité
des données actuelles.

Après une importation réussie, Garage vous demande de redémarrer
l'application pour utiliser les données restaurées.

💡 Une sauvegarde régulière vous garantit tranquillité et sécurité.

⚠️ L'importation remplace toute la base : elle ne doit pas servir à
synchroniser deux postes. Utilisez pour cela la synchronisation ci-dessous.

---

🔄 Synchronisation entre postes

Garage peut être utilisé sur plusieurs ordinateurs (par exemple un PC
Linux et un ou plusieurs Mac) qui partagent les mêmes véhicules. Le
nombre de postes n'est pas limité.

La synchronisation passe par un dossier partagé entre les postes :
un dossier synchronisé (Syncthing…) ou un partage réseau (NAS, SMB).

- Chaque poste écrit son propre fichier dans le sous-dossier « garage »
  de ce dossier partagé.
- La base de données elle-même n'est jamais copiée dans le dossier partagé.
- La synchronisation est automatique : au démarrage, toutes les minutes,
  quelques secondes après une modification, et à la fermeture.
- L'unité de synchronisation est le véhicule : sa version la plus récente
  remplace l'ancienne, avec ses pleins, entretiens et préconisations.
- Les photos sont copiées automatiquement.

Le réglage se trouve dans Paramètres > Données :

- Nom de ce poste : un nom lisible (par exemple « inspiron » ou « macbook »).
- Dossier d'échange : choisissez le même dossier partagé sur chaque poste.
  La première fois, Garage vous demande l'autorisation d'y créer le
  sous-dossier « garage ».
- Synchroniser maintenant : lance une synchronisation sans attendre.

L'état de la synchronisation est affiché en haut à droite de la fenêtre,
à côté du bouton Paramètres. Un clic sur cet indicateur ouvre les réglages,
ou les conflits s'il y en a.

🛟 Sécurité

- Avant chaque synchronisation qui modifie vos données, Garage fait une
  sauvegarde complète de la base (les 10 dernières sont conservées dans
  le dossier backups de vos données).
- Avant de supprimer un véhicule supprimé sur un autre poste, Garage en
  garde une copie (dossier backups/suppressions).
- Si le dossier partagé est indisponible (ordinateur hors de la maison,
  partage non monté), Garage fonctionne normalement et synchronise plus tard.

⚖️ Conflits

Un conflit apparaît quand le même véhicule a été modifié sur deux postes
avant qu'ils aient pu se synchroniser. Votre choix est ensuite transmis
à tous les postes. Garage n'écrase alors rien et vous
demande de choisir :

- garder la version de ce poste ;
- prendre la version de l'autre poste ;
- conserver les deux : la version de l'autre poste devient un nouveau
  véhicule « (copie …) », que vous pourrez supprimer après comparaison.

Si un véhicule a été supprimé sur un poste et modifié sur l'autre, Garage
vous demande s'il faut le conserver ou accepter la suppression.

💡 Pour éviter les conflits, chaque personne saisit de préférence les
informations de son propre véhicule.

🚀 Mise en route sur deux postes qui ont déjà des données

Si les deux postes contiennent déjà les mêmes véhicules, suivez cet ordre
une seule fois :

1. Sur le premier poste (celui dont les données font référence), installez
   la nouvelle version de Garage et lancez-la une fois.
2. Sur ce premier poste, exportez une sauvegarde (Paramètres > Données).
3. Sur le second poste, installez la nouvelle version, importez cette
   sauvegarde, puis redémarrez Garage.
   Ne saisissez rien sur le second poste entre les étapes 1 et 3.
4. Sur chaque poste, choisissez le nom du poste et le même dossier
   d'échange.

Si le second poste ne contient encore aucun véhicule, les étapes 2 et 3
sont inutiles : les véhicules arriveront à la première synchronisation.

➕ Ajouter un poste à une synchronisation existante

- Poste sans aucun véhicule : installez Garage, puis choisissez le nom du
  poste et le même dossier d'échange. Les véhicules arrivent à la
  première synchronisation.
- Poste qui contient déjà des véhicules : exportez d'abord une
  sauvegarde depuis un poste déjà synchronisé et importez-la sur le
  nouveau poste, puis choisissez le dossier d'échange. Sinon, ses
  véhicules seraient considérés comme d'autres véhicules et
  apparaîtraient en double.

---

👓️ Paramètres > Apparence

Cette section permet de choisir le thème de l'application.

Plusieurs thèmes sont proposés :

- 🕶️ Des thèmes sombres
- 👓️ Des thèmes clairs
- 🤡 Des thèmes rigolos

Le changement de thème est appliqué immédiatement.

---

❓ Paramètres > Aide

Cette aide est disponible directement dans Paramètres > Aide.

Vous pouvez la consulter à tout moment depuis l'application.

---

❓ Questions fréquentes ❓
 
🚘 Le message « Aucun véhicule » s'affiche

C'est normal lors du premier lancement.

Ouvrez Paramètres > Véhicules, puis cliquez sur Ajouter pour commencer.

---

⛽ Le total d'un plein est-il obligatoire ?

Non.

Si vous indiquez les litres et le prix/L, vous pouvez laisser le total vide.
Garage le calculera automatiquement.

---

🔧 Pourquoi aucun type d'entretien n'est proposé ?

Les types d'entretien sont configurés par véhicule.

Ouvrez Paramètres > Entretien pour créer les types nécessaires avant de
saisir un entretien.

---

🔄 L'indicateur affiche « dossier indisponible »

Le dossier d'échange n'est pas accessible : partage réseau non monté,
ordinateur hors de la maison ou NAS éteint.

Garage continue de fonctionner normalement. La synchronisation reprend
toute seule dès que le dossier est de nouveau accessible.

Sur Mac, reconnectez si besoin le partage depuis le Finder
(Aller > Se connecter au serveur).

---

🔄 Un véhicule est en double après une synchronisation

Les deux postes avaient probablement des données sans avoir suivi la
procédure de mise en route (voir « Synchronisation entre postes »).

Comparez les deux véhicules, puis supprimez celui qui ne sert plus :
la suppression sera transmise à l'autre poste.

---

🔄 Un conflit de synchronisation s'affiche

Le même véhicule a été modifié sur deux postes. Aucune version n'a été
perdue : cliquez sur l'indicateur en haut à droite, lisez la description
du conflit et choisissez la version à conserver.

---

🍎 macOS bloque l'application au lancement

- ⚙️ Cliquez sur Préférences Système
- 🔑 Confirmez l'autorisation d'ouvrir Garage

---

🏁 En résumé

Garage, c'est :

- 🚗 un suivi clair de vos véhicules
- ⛽ un historique des pleins
- 🔧 un historique complet des entretiens
- 🚨 des rappels pour anticiper les opérations à prévoir
- 📊 des graphiques pour suivre l'évolution dans le temps
- 🔒 des données conservées localement
- 🔄 une synchronisation entre vos postes, si vous le souhaitez

 🛣️ Bonne route avec Garage 🚦
