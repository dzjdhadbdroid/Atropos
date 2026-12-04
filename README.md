# ATROPOS — application Windows (non testée)

Une fois installée, ATROPOS se pilote entièrement depuis sa fenêtre : installation de l'environnement, import, analyse, validation, montage, prévisualisation et export. Aucune ligne de commande côté utilisateur.

Les modules Python sont embarqués dans l'application (`src-tauri/resources/py`). L'application crée elle-même son environnement Python isolé et lance les analyses en arrière-plan.

## Étape 1 — Obtenir l'installateur (une seule fois)

Il faut compiler l'application pour produire un `.exe` d'installation. Deux possibilités.

### Option A — Sans rien installer : compilation dans le cloud (GitHub Actions)
1. Crée un dépôt GitHub (privé de préférence).
2. Envoie-y **tout le contenu du dossier `atropos-ui`**, y compris le dossier caché `.github`, avec « Add file → Upload files » (glisse-dépose les fichiers et dossiers).
3. Onglet **Actions** → « build-windows » → **Run workflow**.
4. Quand c'est terminé (quelques minutes), ouvre l'exécution et télécharge l'artefact **atropos-windows** : c'est l'installateur `.exe`.

### Option B — Sur ton PC, par double-clic
1. Installe une fois : **Node.js** (LTS), **Rust** (rustup.rs) et les **Visual Studio Build Tools** (charge de travail « Développement Desktop en C++ »).
2. Double-clique sur **`build.bat`**. Il installe les dépendances, génère les icônes et compile.
3. L'installateur apparaît dans `src-tauri\target\release\bundle\nsis\`.

## Étape 2 — Installer et lancer
Exécute l'installateur, puis ouvre ATROPOS. Windows peut afficher un avertissement SmartScreen, car l'installateur n'est pas signé : « Informations complémentaires » → « Exécuter quand même ».

## Étape 3 — Premier lancement : installation automatique
ATROPOS affiche une liste de ce qui manque et un bouton **« Installer automatiquement ce qui manque »**. Il installe, avec une connexion Internet :
- Python 3.12 et FFmpeg, via `winget` (Windows peut demander une autorisation) ;
- un environnement isolé, puis les bibliothèques d'analyse (Whisper, OpenCV, Silero VAD, etc.), ce qui prend plusieurs minutes et plusieurs Go.

Si une étape n'est pas détectée juste après l'installation, ferme puis rouvre ATROPOS et relance le bouton : Windows doit parfois recharger ses chemins.
Le modèle de transcription Whisper se télécharge au premier usage.

## Étape 4 — Utiliser
1. **Projets** : donne un nom, choisis tes rushs, clique sur **Importer et tout analyser**. La barre de progression en bas suit les étapes.
2. **Derush** : relis la transcription, clique une phrase pour aller au bon endroit de la vidéo, valide ou refuse les suggestions.
3. **Auto Cut** : règle l'intensité, génère le montage, prévisualise-le, annule ou rétablis, réorganise ou modifie les passages.
4. **Export** : exporte la timeline (FCPXML et EDL) et importe-la dans DaVinci Resolve (File → Import → Timeline).

## Limites connues
- **Rien n'a été compilé ni exécuté.** Le TypeScript a seulement passé une vérification de syntaxe partielle, et le Rust n'a pas été vérifié. Attends-toi à des erreurs de compilation à corriger : envoie-les-moi telles quelles.
- Windows 10 ou 11 avec `winget` (Programme d'installation d'applications) est nécessaire pour l'installation automatique de Python et FFmpeg.
- Les points de coupe se modifient en saisissant des secondes, sans réglage visuel sur la timeline.
- La clé API du cloud n'est gardée qu'en mémoire : elle est à ressaisir à chaque lancement.
- Le lecteur vidéo dépend des codecs de WebView2 : MP4 en H.264 passe en général, pas toujours MKV ou AVI.
- Pas de mise à jour automatique : une nouvelle version demande un nouvel installateur.
- Les modules d'analyse eux-mêmes n'ont pas encore été testés sur de vrais rushs.
