# jimenezgomez.org

**Versión: 1.2.5** · [CHANGELOG](CHANGELOG.md)

Sitio personal de Francisco Javier Jiménez Gómez: `index.html` en la raíz es la
landing de portfolio (en español, independiente de Hugo) y el blog se genera con
**Hugo** + tema **Stack** bajo `/posts`.

## Estructura

| Ruta | Qué hay |
|---|---|
| `layouts/index.html` | Landing de portfolio (la portada real: la genera Hugo) |
| `index.html` | Copia antigua de la landing. **No** se publica: vive fuera de `public/` |
| `content/posts/YYYY-MM-DD-slug/index.md` | Artículos: cada uno en su carpeta con sus imágenes |
| `layouts/`, `assets/` | Sobrescrituras del tema (`themes/stack` no se toca) |
| `static/` | Ficheros servidos tal cual (`contact.php`, `img/`, `og/`) |
| `public/` | Salida de Hugo. **Se versiona**: el deploy es su espejo por FTP |
| `tools/`, `scripts/` | Generación de imágenes OG, hooks, mantenimiento de posts |

## Construir y publicar

```bash
make build     # genera public/ con Hugo
make deploy    # build + subida por FTP a /jimenezgomez.org/
make serve     # preview en http://localhost:1313
make help      # lista completa de targets
```

El `.env` (no versionado) lleva `FTP_SERVER` / `FTP_USERNAME` / `FTP_PASSWORD`.
El Makefile funciona igual en local, en Drone y en GitHub Actions: usa la
herramienta si está en el entorno y, si no, la lanza en contenedor oficial.

## Publicar un artículo

Un artículo publicado no vive solo en este repositorio. Al publicarlo hay que
acuñar su DOI, archivarlo en el repo `laia` y hacer que aparezca en
`laia.brisecom.org`. Eso es una orden, no cinco:

```bash
make publish-article ART=2026-12-03-echoes-to-assimilation-shockwaves
make publish-article ART=content/blog/<slug> YES=1   # sin preguntar
```

Lo que hace, en este orden:

| Paso | Qué |
|:--|:--|
| 1 | Si el post no tiene `doi:`, genera el PDF y publica el depósito en Zenodo, y escribe el DOI en el frontmatter y un bloque «Cite this article». |
| 2 | `make build` + `make ftp-deploy`: el blog sirve ya el DOI. |
| 3 | Copia el artículo a `articles/` del repo `laia`, regenera su índice y hace commit + push. |
| 4 | `make art-sync` en la web de LAIA: nueva tarjeta, commit, push y deploy. |
| 5 | Commit de lo generado aquí (`content/blog` y `public/`). |

Es idempotente: si el DOI ya está en el frontmatter **no** se acuña otro
(publicar en Zenodo es irreversible), y si no hay cambios no se commitea nada.
El script es [`tools/publish_article.py`](tools/publish_article.py); el Makefile
solo lo llama. Rutas de los otros repos en `LAIA_REPO` y `LAIA_WEB_REPO` (por
defecto, hermanos de este directorio).


## Versionado

```bash
make version                 # versión actual (VERSION)
make version-bump BUMP=minor # sube minor/major/patch
make changelog-new           # prepara la entrada en CHANGELOG.md
make readme-check            # verifica que README y CHANGELOG citan la versión
make tag                     # tag <versión>-YYYYMMDDHHMM
make release                 # tag + push de tags a todos los remotos
```

La lógica de esta sección viene de [**makeit**](file:///home/user/data/repo/makeit)
(0.3.0), que es la referencia. Aquí está copiada de forma autocontenida a
propósito: este Makefile tiene que correr en CI, donde el repo de makeit no está.

## Remotos

El repo se replica en dos forjas:

| Remoto | URL |
|---|---|
| `origin` | `github.com/javi-jimenez/jimenezgomez.org` |
| `gitea` | `gitea.app.brisecom.net/gitea/jimenezgomez.org` (privado) |

```bash
make push-all     # commit + push a ambos, informando de cuál falla
make push-tags    # sube los tags a ambos
```

### Credenciales

Los dos remotos van por **SSH**, con la clave cargada en el agente de la sesión:
no hay contraseñas ni tokens en juego al empujar, y no se pide nada.

| Remoto | Transporte | Clave |
|---|---|---|
| `origin` | SSH (`git@github.com:…`) | `~/.ssh/id_rsa-github` |
| `gitea` | SSH (`git@gitea.app.brisecom.net:…`) | `~/.ssh/id_ed25519_gitea` (`hek-push` en Gitea) |

Si alguna vez pide passphrase en consola, es que falta `SSH_AUTH_SOCK` en el
shell (ver el bloque de `~/.bashrc`) o que hay que añadir la clave con
`ssh-add`. Comprobación rápida, sin efectos:

```bash
ssh -o BatchMode=yes -T git@gitea.app.brisecom.net   # "Hi there, gitea!"
ssh -o BatchMode=yes -T git@github.com               # "successfully authenticated"
```

En Gitea, el **SSH entra por el puerto 22 a través del router TCP de Traefik**
(hacia el OpenSSH del host, que delega en Gitea), así que no hace falta puerto
raro ni `:~2222` en la URL. La URL canónica es la que publica la API:

```
git@gitea.app.brisecom.net:gitea/jimenezgomez.org.git
```

Hay además un **token de API** en `~/.config/gitea/token` (0600), que se usa
solo para la API REST (crear repos, consultar metadatos). No interviene en
`git push`. Se revoca en Gitea → *Settings → Applications*.

### Remotos lentos

El repositorio de Gitea vive en un sistema de ficheros sin locking (s3fs), y un
`push` normal falla al descomprimir el pack:

```
remote unpack failed: index-pack abnormal exit
```

Por eso `GIT_SLOW_REMOTES = gitea` hace que `push`, `push-all`, `push-tags` y
`release` empujen a ese remoto con `-c pack.threads=1 --no-thin` **solo a él**.
GitHub sigue con `push` normal. Ya no hay que recordar el workaround a mano.

## Convenciones de contenido

- Carpeta `YYYY-MM-DD-slug`, `index.md` con frontmatter YAML y `layout: post`.
- Imágenes **co-locadas** con el artículo, nunca en `/static`.
- `hugo.toml`: `mainSections = ['posts']`, `unsafe = true` en goldmark (permite
  HTML en markdown).

## Portadas

Cada artículo tiene su propia portada: un **motivo** (dibujo geométrico) y una
**paleta** elegidos por tema, no una plantilla con el título encima. El generador
está en `tools/coverart/`:

| Fichero | Qué define |
|---|---|
| `specs.py` | El reparto: qué motivo y qué paleta lleva cada artículo |
| `motifs.py` | Los motivos (redes, capas, fractales, sellos, órbitas…) |
| `palettes.py` | Las paletas (oscuras y claras) |
| `compose.py` | Composición: fondo, grano, velo, tipografía |

```bash
cd tools
python3 -m coverart --list          # ver el reparto motivo/paleta
python3 -m coverart --all           # generar todas
python3 -m coverart <slug>          # generar una
```

Escribe `og-image.svg` y lo rasteriza a `og-image-1200x630.png` (y 600×315). El
frontmatter apunta al **PNG**: las redes sociales no renderizan SVG en
`og:image`.

**Regla**: ninguna pareja (motivo, paleta) se repite. Si dos artículos comparten
tema, comparten motivo y cambian de paleta y de parámetros, de modo que se
reconocen como familia sin confundirse. Un artículo sin entrada en `specs.py`
recibe una plantilla sobria y un aviso.

El hook `pre-commit` regenera la portada **sólo de los artículos que entran en el
commit**, así que no hay que acordarse de nada.
