#!/usr/bin/env python3
"""Publica un artículo del blog: una sola orden, los cuatro sitios.

Publicar una pieza toca cuatro cosas que hasta ahora se hacían a mano y en un
orden que importa:

  1. **Zenodo** — si el artículo aún no tiene DOI, se genera el PDF, se crea el
     depósito, se enseña para revisarlo y se publica (permanente). El DOI vuelve
     al frontmatter del post, que es lo que lo hace visible en la web.
  2. **El blog** — build + subida por FTP, y commit de lo generado. Después del
     punto 1, para que el sitio sirva ya el DOI.
  3. **El repo `laia`** — copia archivada del artículo en `articles/`, con su
     frontmatter, y el índice regenerado (`make articles`).
  4. **La web `laia.brisecom.org`** — `make art-sync` para que la tarjeta exista,
     y `make release` (deploy + push).

Los pasos son idempotentes: si el DOI ya está en el frontmatter no se vuelve a
acuñar (acuñar es irreversible); si la copia archivada ya coincide no se
reescribe; si no hay cambios, no se hace commit.

Uso:
    python3 tools/publish_article.py <slug-o-carpeta> [opciones]

Opciones:
    --dry-run          enseña el plan y no toca nada
    --yes              no pregunta (el depósito en Zenodo es irreversible)
    --skip-zenodo      no acuña DOI (útil para corregir un post ya publicado)
    --skip-deploy      no sube el blog por FTP
    --skip-laia        no toca el repo laia
    --skip-web         no toca la web de LAIA
    --related-doi DOI  relación "isSupplementTo" en el depósito de Zenodo

Variables de entorno:
    LAIA_REPO       ruta al repo de contenido   (por defecto ../laia)
    LAIA_WEB_REPO   ruta a la web de LAIA       (por defecto ../laia.brisecom.org)
    ZENODO_TOKEN    token de Zenodo (si falta, se lee ~/.config/laia/zenodo.token)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BLOG_ROOT = Path(__file__).resolve().parent.parent
BLOG_CONTENT = BLOG_ROOT / "content" / "blog"

LAIA_REPO = Path(os.environ.get("LAIA_REPO") or BLOG_ROOT.parent / "laia")
LAIA_WEB_REPO = Path(os.environ.get("LAIA_WEB_REPO")
                     or BLOG_ROOT.parent / "laia.brisecom.org")

ZENODO_API = "https://zenodo.org/api/deposit/depositions"
ZENODO_UA = "brisecom-blog-publisher/1.0 (+https://jimenezgomez.org)"
TOKEN_FILE = Path.home() / ".config" / "laia" / "zenodo.token"

BLOG_URL = "https://jimenezgomez.org/blog/{slug}/"
AUTHOR = "Francisco Javier Jiménez Gómez"
AFFILIATION = "Brisecom SL / LAIA Project"
ORCID = "0009-0007-1082-431X"

CITE_MARKER = "## Cite this article"

KEY_RE = re.compile(r"^([A-Za-z_][\w-]*):\s*(.*)$")


# ---------------------------------------------------------------------------
# Front matter del post
# ---------------------------------------------------------------------------


def split_front_matter(text: str) -> tuple[str, str]:
    """(front matter con sus ---, cuerpo). Lanza si no hay front matter."""
    if not text.startswith("---"):
        raise SystemExit("error: el post no empieza por front matter YAML")
    end = text.find("\n---", 3)
    if end == -1:
        raise SystemExit("error: front matter sin cerrar")
    return text[: end + 4], text[end + 4 :]


def parse_scalars(fm: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in fm.splitlines()[1:]:
        if line.strip() == "---":
            break
        match = KEY_RE.match(line)
        if match:
            fields[match.group(1)] = match.group(2).strip().strip("\"'")
    return fields


def set_scalar(fm: str, key: str, value: str) -> str:
    """Insert or replace a scalar key, keeping the rest byte-identical."""
    line = f'{key}: "{value}"'
    pattern = re.compile(rf"^{re.escape(key)}:.*$", re.MULTILINE)
    if pattern.search(fm):
        return pattern.sub(line, fm, count=1)
    # Colocar tras una clave que siempre existe, para no romper el orden.
    for anchor in ("doi", "og_image", "image", "description"):
        m = re.search(rf"^{anchor}:.*$", fm, re.MULTILINE)
        if m:
            return fm[: m.end()] + "\n" + line + fm[m.end() :]
    return fm.replace("\n---", f"\n{line}\n---", 1)


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------


def run(cmd: list[str], cwd: Path, *, dry: bool, check: bool = True) -> None:
    printable = " ".join(cmd)
    if dry:
        print(f"   [dry-run] ({cwd.name}) {printable}")
        return
    print(f"   ({cwd.name}) {printable}")
    result = subprocess.run(cmd, cwd=cwd)
    if check and result.returncode != 0:
        raise SystemExit(f"error: falló `{printable}` en {cwd}")


def git_commit_push(repo: Path, message: str, *, dry: bool, files: list[str]) -> None:
    """Commit solo si hay algo que commitear; push siempre que se commitee."""
    if dry:
        print(f"   [dry-run] ({repo.name}) git add {' '.join(files)} && commit && push")
        return
    subprocess.run(["git", "add", *files], cwd=repo, check=True)
    staged = subprocess.run(
        ["git", "diff", "--cached", "--quiet"], cwd=repo
    ).returncode
    if staged == 0:
        print(f"   ({repo.name}) sin cambios que commitear")
        return
    print(f"   ({repo.name}) commit")
    subprocess.run(["git", "commit", "-m", message], cwd=repo, check=True)
    print(f"   ({repo.name}) push")
    subprocess.run(["git", "push"], cwd=repo, check=True)


def deploy_committed(repo: Path, *, dry: bool) -> None:
    """Despliega lo COMMITEADO, no el árbol de trabajo.

    Los sitios se construyen desde el directorio de trabajo, y ahí puede haber
    trabajo a medias de otra sesión. Publicar eso sin querer es el accidente
    caro: se construye en un worktree temporal en HEAD, con el `.env` copiado
    para las credenciales, y se despliega desde allí.
    """
    if dry:
        print(f"   [dry-run] ({repo.name}) desplegaría un worktree limpio de HEAD")
        return
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=repo,
                           capture_output=True, text=True).stdout.strip()
    if not dirty:
        run(["make", "deploy"], repo, dry=False)
        return
    print(f"   ({repo.name}) árbol de trabajo con cambios: se despliega HEAD aparte")
    worktree = Path(tempfile.mkdtemp(prefix=f"deploy-{repo.name}-"))
    try:
        subprocess.run(["git", "worktree", "add", "--detach", str(worktree), "HEAD"],
                       cwd=repo, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        env_file = repo / ".env"
        if env_file.exists():
            shutil.copy2(env_file, worktree / ".env")
        run(["make", "deploy"], worktree, dry=False)
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(worktree)],
                       cwd=repo, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(worktree, ignore_errors=True)


def ask(question: str, *, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    answer = input(f"{question} [y/N] ").strip().lower()
    return answer in ("y", "yes", "s", "si", "sí")


# ---------------------------------------------------------------------------
# Paso 1 · PDF y Zenodo
# ---------------------------------------------------------------------------


def make_pdf(post_dir: Path, slug: str, fm: dict[str, str], workdir: Path) -> Path:
    """PDF del artículo con el pipeline de PDFs de LAIA (pandoc + xelatex)."""
    script = LAIA_REPO / "pdf" / "generate_pdfs.sh"
    if not script.exists():
        raise SystemExit(f"error: no existe {script} (¿LAIA_REPO mal puesto?)")

    # El script nombra la salida con el nombre del .md: copiamos el post como
    # <slug>.md para que el PDF salga con el nombre correcto.
    source = workdir / f"{slug}.md"
    body = split_front_matter((post_dir / "index.md").read_text(encoding="utf-8"))[1]
    # Los subíndices (N₂) no existen en la fuente LaTeX por defecto.
    text = body.replace("₂", "2").replace("₂", "2")
    source.write_text(text, encoding="utf-8")

    env = dict(os.environ)
    env.update(
        TITLE=fm.get("title", slug),
        SUBTITLE="A blog article for jimenezgomez.org",
        AUTHOR=AUTHOR,
        DATE=fm.get("date", "")[:10],
    )
    subprocess.run(["bash", str(script), str(source)], env=env, check=True,
                   stdout=subprocess.DEVNULL)

    produced = LAIA_REPO / "pdf" / "out" / f"{slug}.pdf"
    if not produced.exists():
        raise SystemExit(f"error: pandoc no generó {produced}")
    target = workdir / f"{slug}.pdf"
    shutil.move(str(produced), target)
    return target


def zenodo_call(url: str, token: str, *, payload: dict | None = None,
                method: str = "GET") -> dict:
    data = None
    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": ZENODO_UA,
        "Accept": "application/json",
    }
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:600]
        raise SystemExit(f"error: {method} {url} -> HTTP {exc.code}: {detail}")
    time.sleep(1)  # Zenodo pide ~1 petición por segundo
    return json.loads(raw) if raw else {}


def zenodo_upload(bucket: str, token: str, path: Path) -> None:
    req = urllib.request.Request(
        f"{bucket}/{path.name}",
        data=path.read_bytes(),
        headers={
            "Authorization": f"Bearer {token}",
            "User-Agent": ZENODO_UA,
            "Content-Type": "application/octet-stream",
        },
        method="PUT",
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as response:
            response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:600]
        raise SystemExit(f"error: subida de {path.name} -> HTTP {exc.code}: {detail}")
    time.sleep(1)


def read_token() -> str:
    token = os.environ.get("ZENODO_TOKEN", "").strip()
    if token:
        return token
    if TOKEN_FILE.exists():
        return TOKEN_FILE.read_text().strip()
    raise SystemExit(
        "error: falta ZENODO_TOKEN (o ~/.config/laia/zenodo.token). "
        "Usa --skip-zenodo si no quieres acuñar DOI."
    )


def zenodo_publish(post_dir: Path, slug: str, fm: dict[str, str],
                   *, related_doi: str, assume_yes: bool, dry: bool,
                   workdir: Path) -> tuple[str, str]:
    """Crea, revisa y publica el depósito. Devuelve (doi, url del registro)."""
    print("→ Zenodo: generando el PDF del artículo…")
    if dry:
        print("   [dry-run] generaría el PDF y crearía el depósito")
        return "10.5281/zenodo.DRYRUN", "https://zenodo.org/records/DRYRUN"

    pdf = make_pdf(post_dir, slug, fm, workdir)

    metadata: dict = {
        "title": fm.get("title", slug),
        "upload_type": "publication",
        "publication_type": "other",
        "publication_date": fm.get("date", "")[:10],
        "description": fm.get("description", fm.get("title", slug)),
        "creators": [
            {"name": "Jiménez Gómez, Francisco Javier",
             "orcid": ORCID, "affiliation": AFFILIATION}
        ],
        "access_right": "open",
        "license": "cc-by-nc-sa-4.0",
        "version": "1.0",
        "notes": f"BRISECOM S.L. · blog article · {BLOG_URL.format(slug=slug)}",
    }
    tags = re.findall(r"^\s+-\s+\"?([^\"\n]+)\"?$",
                      fm.split("tags:")[1].split("categories:")[0], re.MULTILINE) \
        if "tags:" in fm else []
    if tags:
        metadata["keywords"] = [t.strip() for t in tags]
    if related_doi:
        metadata["related_identifiers"] = [{
            "identifier": related_doi,
            "relation": "isSupplementTo",
            "scheme": "doi",
        }]

    token = read_token()
    deposition = zenodo_call(ZENODO_API, token, payload={}, method="POST")
    dep_id = deposition["id"]
    print(f"   borrador {dep_id} creado")

    zenodo_call(f"{ZENODO_API}/{dep_id}", token,
                payload={"metadata": metadata}, method="PUT")
    bucket = zenodo_call(f"{ZENODO_API}/{dep_id}", token)["links"]["bucket"]
    zenodo_upload(bucket, token, pdf)
    zenodo_upload(bucket, token, post_dir / "index.md")

    print(f"\n   Revisa el borrador: https://zenodo.org/deposit/{dep_id}")
    print(f"   título: {metadata['title']}")
    print(f"   ficheros: {pdf.name}, index.md")
    if not ask("   ¿Publicar? El DOI es permanente e irreversible.",
               assume_yes=assume_yes):
        raise SystemExit(
            f"cancelado: el borrador {dep_id} queda privado en Zenodo. "
            "Publícalo a mano o vuelve a lanzar este script."
        )

    record = zenodo_call(f"{ZENODO_API}/{dep_id}/actions/publish", token,
                         method="POST")
    doi = record.get("doi") or record.get("metadata", {}).get("doi")
    url = record.get("links", {}).get("html", f"https://zenodo.org/records/{dep_id}")
    print(f"   ✔ publicado: {doi}")
    return doi, url


# ---------------------------------------------------------------------------
# Paso 2 · El post queda con su DOI
# ---------------------------------------------------------------------------


def write_doi_into_post(post_dir: Path, slug: str, doi: str, zenodo_url: str,
                        *, dry: bool) -> bool:
    path = post_dir / "index.md"
    text = path.read_text(encoding="utf-8")
    fm, body = split_front_matter(text)

    fm = set_scalar(fm, "doi", doi)
    fm = set_scalar(fm, "zenodo_url", zenodo_url)

    # Bloque de cita al final, una sola vez y solo si el post no lo trae.
    if CITE_MARKER not in body:
        body = body.rstrip() + f"""

{CITE_MARKER}

> Jiménez Gómez, Francisco Javier. *{parse_scalars(fm).get('title', slug)}*.
> BRISECOM S.L., {parse_scalars(fm).get('date', '')[:10]}.
> DOI: [{doi}](https://doi.org/{doi}).
> Blog article: <{BLOG_URL.format(slug=slug)}>
"""

    new_text = fm + body
    if new_text == text:
        return False
    if not dry:
        path.write_text(new_text, encoding="utf-8")
    return True


# ---------------------------------------------------------------------------
# Paso 3 · Copia archivada en el repo laia
# ---------------------------------------------------------------------------


def blog_body_to_archive(body: str, slug: str) -> str:
    """Quita la cabecera HTML del post y hace absolutos los enlaces internos.

    El blog abre con un bloque de firma en HTML (autor, institución, fecha). En
    el archivo del repositorio ese HTML no pinta nada: GitHub lo renderiza tal
    cual y la fecha ya está en el frontmatter. Se corta hasta la primera línea
    de prosa y se sustituye por una línea de cita en Markdown.
    """
    lines = body.splitlines()
    # La firma es un bloque HTML que termina en el último </p> de la cabecera:
    # cortar ahí es determinista y no depende de cómo esté partida una frase.
    start = 0
    for index, line in enumerate(lines[:40]):
        if line.strip().endswith("</p>"):
            start = index + 1
    if start == 0:
        # Sin bloque HTML reconocible: cortar hasta la primera línea de prosa.
        while start < len(lines):
            stripped = lines[start].strip()
            if stripped and not stripped.startswith("<") \
                    and not stripped.endswith("<br>"):
                break
            start += 1
    body = "\n".join(lines[start:]).lstrip("\n")
    # Sobra el <br /> que separaba la firma del texto.
    body = re.sub(r"^(?:<br\s*/?>\s*\n)+", "", body)
    body = body.lstrip("\n")
    # /blog/... solo resuelve en el sitio: en el repo tiene que ser absoluto.
    body = re.sub(r"\]\(/blog/", "](https://jimenezgomez.org/blog/", body)
    return body


def zenodo_record(fm_text: str) -> str:
    """URL pública del registro: la del depósito, no la del PDF."""
    fields = parse_scalars(fm_text)
    match = re.search(r"zenodo\.org/records/(\d+)", fields.get("zenodo_url", ""))
    if match:
        return f"https://zenodo.org/records/{match.group(1)}"
    doi = fields.get("doi", "")
    return f"https://doi.org/{doi}" if doi else ""


def archive_header(fm_text: str, slug: str) -> str:
    """Línea de cita que abre la copia archivada."""
    fields = parse_scalars(fm_text)
    doi = fields.get("doi", "")
    record = zenodo_record(fm_text)
    parts = [f"**Published:** <{BLOG_URL.format(slug=slug)}>"]
    if doi:
        parts.append(f"**DOI:** [{doi}](https://doi.org/{doi})")
    if record:
        parts.append(f"**Archived at:** <{record}>")
    return "> " + " · ".join(parts) + "\n"


def archive_front_matter(article_slug: str, fm_text: str, slug: str) -> str:
    fields = parse_scalars(fm_text)
    title = fields.get("title", slug).replace('"', "'")
    lines = [
        "---",
        f'title: "{title}"',
        f"date: {fields.get('date', '')[:10]}",
        "status: Published",
        f"topic: {', '.join(_tags(fm_text))}",
        f"blog: {BLOG_URL.format(slug=slug)}",
        f"doi: {fields.get('doi', '')}",
        f"zenodo: {zenodo_record(fm_text)}",
        "authors: [Francisco Javier Jiménez Gómez]",
        f"affiliation: {AFFILIATION}",
        "license: CC BY-NC-SA 4.0",
        "version: 1.0",
        "---",
        "",
    ]
    return "\n".join(lines)


def _tags(fm_text: str) -> list[str]:
    if "tags:" not in fm_text:
        return []
    chunk = fm_text.split("tags:", 1)[1]
    if "categories:" in chunk:
        chunk = chunk.split("categories:", 1)[0]
    return [line.split("-", 1)[1].strip().strip("\"'")
            for line in chunk.splitlines() if line.strip().startswith("- ")]


def mirror_into_laia(post_dir: Path, slug: str, *, dry: bool) -> bool:
    article_slug = post_dir.name
    text = (post_dir / "index.md").read_text(encoding="utf-8")
    fm, body = split_front_matter(text)

    content = (
        archive_front_matter(article_slug, fm, slug)
        + archive_header(fm, slug)
        + "\n"
        + blog_body_to_archive(body, slug)
    )
    target = LAIA_REPO / "articles" / f"{article_slug}.md"
    if target.exists() and target.read_text(encoding="utf-8") == content:
        print(f"   ({LAIA_REPO.name}) {target.name} ya está al día")
        return False
    if not dry:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        print(f"   ({LAIA_REPO.name}) escrito articles/{target.name}")
    else:
        print(f"   [dry-run] escribiría articles/{target.name}")
    return True


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def wait_for_github(article_slug: str, *, dry: bool, timeout: int = 90) -> None:
    """Espera a que el .md del artículo sea legible en raw.githubusercontent.

    La web de LAIA genera sus tarjetas leyendo GitHub, no el disco: si se lanza
    justo después del push, la API puede devolver todavía la lista anterior.
    """
    if dry:
        return
    url = ("https://raw.githubusercontent.com/javi-jimenez/laia/main/"
           f"articles/{article_slug}.md")
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                if response.status == 200:
                    print("   GitHub ya sirve el artículo")
                    return
        except Exception:
            pass
        time.sleep(3)
    print(f"   ! GitHub aún no sirve articles/{article_slug}.md; "
          "art-sync puede quedarse corto")


def resolve_post(argument: str) -> Path:
    candidate = Path(argument)
    if candidate.is_dir():
        return candidate.resolve()
    if not candidate.is_absolute() and (BLOG_ROOT / candidate).is_dir():
        return (BLOG_ROOT / candidate).resolve()
    matches = sorted(BLOG_CONTENT.glob(f"*-{argument}")) or sorted(
        BLOG_CONTENT.glob(argument))
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise SystemExit("varias coincidencias: " + ", ".join(m.name for m in matches))
    raise SystemExit(f"error: no encuentro el post '{argument}'")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Publica un artículo del blog en los cuatro sitios de una vez."
    )
    parser.add_argument("post", help="carpeta o slug del post")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--skip-zenodo", action="store_true")
    parser.add_argument("--skip-deploy", action="store_true")
    parser.add_argument("--skip-laia", action="store_true")
    parser.add_argument("--skip-web", action="store_true")
    parser.add_argument("--related-doi", default="")
    args = parser.parse_args()

    post_dir = resolve_post(args.post)
    # La URL y el nombre del fichero archivado llevan la fecha; el PDF de Zenodo
    # no, para que el asset se lea como el artículo y no como una versión.
    slug = post_dir.name
    stem = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", slug)
    text = (post_dir / "index.md").read_text(encoding="utf-8")
    fm, _ = split_front_matter(text)
    fields = parse_scalars(fm)

    print(f"→ artículo: {post_dir.name}")
    print(f"   título: {fields.get('title', '?')}")
    print(f"   fecha : {fields.get('date', '?')[:10]}")
    if fields.get("draft") == "true":
        raise SystemExit("error: el post está en draft: true")

    workdir = Path(tempfile.mkdtemp(prefix=f"publish-{slug}-"))
    try:
        # 1 · DOI
        doi = fields.get("doi", "")
        if doi:
            print(f"→ Zenodo: ya tiene DOI ({doi}); no se acuña otro")
            zenodo_url = fields.get("zenodo_url", f"https://doi.org/{doi}")
        elif args.skip_zenodo:
            print("→ Zenodo: omitido (--skip-zenodo)")
            zenodo_url = ""
        else:
            doi, zenodo_url = zenodo_publish(
                post_dir, stem, fields,
                related_doi=args.related_doi,
                assume_yes=args.yes, dry=args.dry_run, workdir=workdir,
            )
            if write_doi_into_post(post_dir, slug, doi, zenodo_url,
                                   dry=args.dry_run):
                print("   DOI escrito en el frontmatter del post")
                fm, _ = split_front_matter(
                    (post_dir / "index.md").read_text(encoding="utf-8")) \
                    if not args.dry_run else (fm, "")

        # 2 · Blog: build + FTP + commit
        if args.skip_deploy:
            print("→ Blog: sin deploy (--skip-deploy)")
        else:
            print("→ Blog: build y subida por FTP")
            run(["make", "build"], BLOG_ROOT, dry=args.dry_run)
            run(["make", "ftp-deploy"], BLOG_ROOT, dry=args.dry_run)

        # 3 · Repo laia
        if args.skip_laia:
            print("→ laia: omitido (--skip-laia)")
        else:
            print(f"→ laia: archivando en {LAIA_REPO}")
            mirror_into_laia(post_dir, slug, dry=args.dry_run)
            run([sys.executable, "scripts/article_index.py"], LAIA_REPO,
                dry=args.dry_run)
            git_commit_push(
                LAIA_REPO,
                f"Add article: {fields.get('title', slug)}\n\n"
                f"Archived copy of {BLOG_URL.format(slug=slug)} with its DOI.",
                dry=args.dry_run,
                files=["README.md", "articles"],
            )

        # 4 · Web de LAIA
        if args.skip_web:
            print("→ web LAIA: omitido (--skip-web)")
        else:
            print(f"→ web LAIA: sincronizando tarjetas en {LAIA_WEB_REPO}")
            wait_for_github(slug, dry=args.dry_run)
            run(["make", "art-sync"], LAIA_WEB_REPO, dry=args.dry_run)
            git_commit_push(
                LAIA_WEB_REPO,
                f"List the article: {fields.get('title', slug)}",
                dry=args.dry_run,
                files=["data/articles.yaml", "layouts/partials/articles.html"],
            )
            deploy_committed(LAIA_WEB_REPO, dry=args.dry_run)

        # 5 · Blog: commit de lo generado (public/ + frontmatter)
        print("→ Blog: commit de lo generado")
        git_commit_push(
            BLOG_ROOT,
            f"Publish article: {fields.get('title', slug)}\n\n"
            f"DOI {doi or '(pendiente)'}",
            dry=args.dry_run,
            files=["content/blog", "public"],
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    print("\n✔ hecho.")
    if doi:
        print(f"   DOI: https://doi.org/{doi}")
    print(f"   post: {BLOG_URL.format(slug=slug)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
