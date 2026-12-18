"""Build the standalone POSIX installer from a tagged dctracker source distribution."""

import argparse
import json
import re
import shlex
import tarfile
import tomllib
from email.parser import BytesParser
from pathlib import Path

from dct.core.version import normalize_version


def _bootstrap_messages(catalog):
    keys = ("preparing", "bootstrap", "reuse_install", "incomplete", "migrate", "restore", "path_failed")
    cases = []
    for language, words in catalog.items():
        if not re.fullmatch("[a-z]{2}", language):
            raise ValueError("Invalid installer language")
        values = [f"        {key}={shlex.quote(words[key])}" for key in keys]
        cases.extend([f"    {language}|{language}[-_.]*)", *values, "        ;;"])
    return "\n".join(cases).encode()


def build_installer(tag: str, sdist: Path, output: Path) -> None:
    version = normalize_version(tag)
    if tag != f"v{version}":
        raise ValueError(f"Expected the release tag v{version}")

    with tarfile.open(sdist, "r:gz") as archive:
        def read(name: str) -> bytes:
            path = f"dctracker-{version}/{name}"
            members = [member for member in archive.getmembers() if member.name == path]
            if len(members) != 1 or not members[0].isfile():
                raise ValueError(f"Expected one regular {path} in {sdist}")
            with archive.extractfile(members[0]) as stream:
                return stream.read()

        metadata = BytesParser().parsebytes(read("PKG-INFO"), headersonly=True)
        project = tomllib.loads(read("pyproject.toml").decode())["project"]
        if (metadata.get_all("Name") != ["dctracker"] or metadata.get_all("Version") != [version]
                or project["name"] != "dctracker" or project["version"] != version):
            raise ValueError("Package identity or version disagrees with the release tag")
        source = read("scripts/install.sh")
        languages = b"    # dct-installer-languages"
        if languages in source:
            catalog = json.loads(read("dct/assets/setup-strings.json"))
            source = source.replace(languages, _bootstrap_messages(catalog))

    marker = b"\nrelease_package=''\n"
    if source.count(marker) != 1:
        raise ValueError("The source distribution has no unique installer version placeholder")
    asset = source.replace(marker, f"\nrelease_package='dctracker[mcp,pg]=={version}'\n".encode())
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with output.open("xb") as stream:
            stream.write(asset)
    except FileExistsError:
        if output.read_bytes() != asset:
            raise ValueError(f"Different content already exists at {output}") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag", help="Exact v-prefixed release tag")
    parser.add_argument("sdist", type=Path, help="Published .tar.gz or its identical local build artifact")
    parser.add_argument("--output", type=Path, required=True, help="Destination file for the release asset")
    args = parser.parse_args()
    try:
        build_installer(args.tag, args.sdist, args.output)
    except (OSError, KeyError, ValueError, tarfile.TarError) as exc:
        parser.exit(1, f"Installer generation failed: {exc}\n")
    print(f"Built {args.output} for {args.tag}")


if __name__ == "__main__":
    main()
