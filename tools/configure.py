#!/usr/bin/env python

# Copyright (C) Krzysztof Jakubowski <nadult@fastmail.fm>
# This file is part of libfwk. See license.txt for details.

import argparse
import enum
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from urllib.parse import urlparse

# TODO: better naming, especially differentiation between packages which can be downloaded
# from potentially unsafe sources (like libfwk github) from those which can be built locally
# or downloaded from conan center.

# TODO: add install-files and settings to conan recipes
# TODO: add build command as well?
# TODO: unify cmake classes from configure & build commands?
# TODO: build package, etc should by default handle only buildable packages? Missing packages should
#       only generate a warning?
# TODO: rename packages -> dependencies in appropriate places
# TODO: verify that ninja is installed?
# TODO: verify that dependencies are downloaded/built correctly before running configure?
# TODO: iterator_debug_level in shaderc-combined
# TODO: Fix shaderc-combined: it's too large... unity-builds for spirv-opt?
# TODO: better printing for conan command
# TODO: autoclear when package configuration changed? we could store keys and compare them
# TODO: inconsistent sys.exit(1) / raise
# TODO: cleaner way to construct CMakeRecipe
# TODO: option to extract package dependency graph for building workflows; Currently packages are
#       basically built multiple times in different workflows if there are dependencies between them

# =================================================================================================
# region                                  Common functions
# =================================================================================================


class Color(enum.Enum):
    DEFAULT = 0
    BLACK = 30
    RED = 31
    GREEN = 32
    YELLOW = 33
    BLUE = 34
    MAGENTA = 35
    CYAN = 36
    WHITE = 37
    HI_BLACK = 90
    HI_RED = 91
    HI_GREEN = 92
    HI_YELLOW = 93
    HI_BLUE = 94
    HI_MAGENTA = 95
    HI_CYAN = 96
    HI_WHITE = 97


class Style(enum.Enum):
    REGULAR = 0
    BOLD = 1
    UNDERLINE = 4


def ansi_code(color: Color, style: Style = Style.REGULAR) -> str:
    if color == Color.DEFAULT:
        return f"\033[{style.value}m"
    return f"\033[{style.value};{color.value}m"


def ansi_reset_code() -> str:
    return "\033[0m"


def stylize_text(text: str, color: Color, style: Style = Style.REGULAR) -> str:
    return f"{ansi_code(color, style)}{text}{ansi_reset_code()}"


def print_title(title: str, color: Color = Color.DEFAULT, style: Style = Style.REGULAR):
    title_width = len(title) + 2
    title = f" {ansi_code(color, style)}{title}{ansi_reset_code()} "
    console_width = min(shutil.get_terminal_size((80, 20)).columns, 100)
    left_width = (console_width - title_width) // 2
    right_width = console_width - title_width - left_width
    left_width = max(left_width, 3)
    right_width = max(right_width, 3)
    print(f"\n{'=' * left_width}{title}{'=' * right_width}\n")


def print_color(text: str, color: Color, style: Style = Style.REGULAR):
    print(stylize_text(text, color, style))


def print_step(text: str):
    print_color(f"\n(*) {text}", Color.DEFAULT, Style.BOLD)


def print_error(text: str):
    print_color(text, Color.RED, Style.BOLD)


def copy_subdirs(dst_dir: str, src_dir: str, subdirs: list[str]):
    for subdir in subdirs:
        dst_subdir = os.path.join(dst_dir, subdir)
        src_subdir = os.path.join(src_dir, subdir)
        os.makedirs(dst_subdir, exist_ok=True)
        if os.path.isdir(src_subdir):
            shutil.copytree(src_subdir, dst_subdir, dirs_exist_ok=True)


# File patterns are regexes matching relative paths. Additionally after colon they can have
# a new name for the file. In such case it shouldn't be a regex, but a simple path.
def install_files(dst_dir: str, src_dir: str, file_patterns_or_renames: list[str]):
    # Copy files from src_dir to dst_dir if they match any of the patterns (without fnmatch)
    os.makedirs(dst_dir, exist_ok=True)

    file_patterns = [p for p in file_patterns_or_renames if ":" not in p]
    compiled_patterns = [re.compile(p) for p in file_patterns]
    file_renames = [p.split(":") for p in file_patterns_or_renames if ":" in p]

    for root, _, files in os.walk(src_dir):
        for fname in files:
            src_path = os.path.join(root, fname)
            rel_path = os.path.relpath(src_path, src_dir).replace(os.sep, "/")
            if any(rgx.fullmatch(rel_path) for rgx in compiled_patterns):
                dst_path = os.path.join(dst_dir, *rel_path.split("/"))
                os.makedirs(os.path.dirname(dst_path), exist_ok=True)
                shutil.copy2(src_path, dst_path)
            for old_name, new_name in file_renames:
                if rel_path == old_name:
                    dst_path = os.path.join(dst_dir, *new_name.split("/"))
                    os.makedirs(os.path.dirname(dst_path), exist_ok=True)
                    shutil.copy2(src_path, dst_path)


# Computes first 64 bits (16 hex digits) of sha256 checksum
def compute_sha256_64(file_path: str) -> str:
    sha256 = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            sha256.update(chunk)
    return sha256.hexdigest()[:16]


# Downloads a file from a given URL to a given destination path.
# Function does not verify SSL certificates, so the results must be verified in some way by the caller.
def download_file_unsafe(url: str, dest_path: str):
    import urllib.request

    context = ssl._create_unverified_context()
    with urllib.request.urlopen(url, context=context) as response, open(
        dest_path, "wb"
    ) as out_file:
        shutil.copyfileobj(response, out_file)


def zip_directory(target_dir: str, zip_path_base: str | None = None) -> str | None:
    assert os.path.isdir(target_dir), f"Cannot zip directory: {target_dir}"

    zip_path_base = zip_path_base or target_dir
    zip_path = zip_path_base + ".zip"
    print_step(f"Creating archive: {zip_path}")

    if os.path.exists(zip_path):
        os.remove(zip_path)
    shutil.make_archive(zip_path_base, "zip", root_dir=target_dir, base_dir=".")
    return zip_path


def run_detached(cmd: list[str]):
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    devnull = subprocess.DEVNULL
    subprocess.Popen(cmd, stdout=devnull, stderr=devnull, stdin=devnull, **kwargs)


def check_commands_available(commands: list[str]) -> bool:
    for command in commands:
        if shutil.which(command) is None:
            print_error(
                f"Command missing: {command} please install it first before running this script"
            )
            sys.exit(1)


def find_subdirs(dir: str) -> list[str]:
    return [name for name in os.listdir(dir) if os.path.isdir(os.path.join(dir, name))]


def prepare_dir(dir: str, clean: bool, verbose: bool = True):
    assert not os.path.isfile(dir)
    if clean and os.path.isdir(dir):
        if verbose:
            print(f"Cleaning target directory: {dir}")
        shutil.rmtree(dir)
    os.makedirs(dir, exist_ok=True)


def prepare_target_dir(dir: str, clean: bool):
    if clean:
        for subdir in find_subdirs(dir):
            subdir_path = os.path.join(dir, subdir)
            shutil.rmtree(subdir_path)
    os.makedirs(dir, exist_ok=True)


def current_platform() -> str:
    if os.name == "nt":
        return "windows"
    elif os.name == "posix":
        return "linux"
    else:
        raise RuntimeError(f"Unsupported platform: {os.name}")


def valid_platforms() -> list[str]:
    return ["windows", "linux"]


def find_visual_studio_installation() -> str:
    """Find the latest installed Visual Studio."""
    base_path = "C:/Program Files/Microsoft Visual Studio"
    if not os.path.exists(base_path):
        return None
    versions = sorted(os.listdir(base_path), reverse=True)
    for version in versions:
        version_path = os.path.join(base_path, version)
        for edition in ["Enterprise", "Professional", "Community"]:
            edition_path = os.path.join(version_path, edition)
            if os.path.exists(edition_path):
                return edition_path
    return None


def find_vcvars64_bat(visual_studio_path: str) -> str | None:
    path = os.path.join(visual_studio_path, "VC", "Auxiliary", "Build", "vcvars64.bat")
    if os.path.exists(path):
        return pathlib.Path(path).as_posix()
    return None


def get_vcvars_environment(vcvars_path: str) -> dict:
    temp_dir = tempfile.gettempdir()
    temp_batch_file = os.path.join(temp_dir, "temp_vcvars.bat")
    with open(temp_batch_file, "w") as f:
        f.write(f'@call "{vcvars_path}"\n')
        f.write("@set\n")
    cmd = ["cmd", "/q", "/c", temp_batch_file]

    try:
        result = subprocess.run(cmd, shell=True, capture_output=True, text=True, check=True)
    except subprocess.CalledProcessError as e:
        print(f"Error running vcvars64.bat: {e}\nStdout: {e.stdout}\nStderr: {e.stderr}")
        sys.exit(1)
    finally:
        os.remove(temp_batch_file)

    env = {}
    env.update(os.environ)
    for line in result.stdout.strip().split("\n"):
        if "=" in line:
            name, value = line.split("=", 1)
            env[name.strip()] = value.strip().replace("\r", "")
    return env


def visual_studio_year_version(path: str, env: dict) -> tuple[int, int] | None:
    year = None
    for part in reversed(path.split(os.sep)):
        if part.startswith("20") and len(part) == 4 and part.isdigit():
            year = int(part)
            break
    major = env.get("VisualStudioVersion", "").split(".")[0].strip() or None
    major = int(major) if major and major.isdigit() else None
    if year is None and major is not None:
        year = (major == 17 and 2022) or (major == 18 and 2026) or None
    if year is not None and major is not None:
        return (year, major)
    return None


class Generator(enum.Enum):
    NINJA_CLANG_CL = "ninja-clang-cl"
    NINJA_MSVC = "ninja-msvc"
    VS_CLANG_CL = "vs-clang-cl"
    NINJA = "ninja"
    CMAKE_DEFAULT = "cmake-default"


def default_generator() -> Generator:
    return Generator.NINJA_CLANG_CL if os.name == "nt" else Generator.NINJA


@dataclass
class BuildPlatformInfo:
    vs_year: int | None = None
    vs_version: int | None = None
    vs_env: dict | None = None
    vs_path: str | None = None


def windows_build_platform_info(vs_path: str | None = None) -> BuildPlatformInfo:
    vs_path = vs_path or find_visual_studio_installation()
    vcvars64_path = find_vcvars64_bat(vs_path) if vs_path else None
    if not vs_path or not vcvars64_path:
        raise RuntimeError("Visual Studio installation not found or vcvars64.bat is missing.")
    vs_env = get_vcvars_environment(vcvars64_path)
    vs_year_version = visual_studio_year_version(vs_path, vs_env)
    if vs_year_version is None or vs_year_version[0] < 2022:
        raise RuntimeError("Visual Studio 2022 or later is required.")
    return BuildPlatformInfo(*vs_year_version, vs_env, vs_path)


def vs_clang_cl_path(build_platform_info: BuildPlatformInfo | None) -> str:
    """Returns path to clang-cl bundled with Visual Studio (C++ Clang tools component)."""
    assert build_platform_info is not None and build_platform_info.vs_path is not None
    vs_path = build_platform_info.vs_path
    path = os.path.join(vs_path, "VC", "Tools", "Llvm", "x64", "bin", "clang-cl.exe")
    if not os.path.exists(path):
        raise RuntimeError(
            f"clang-cl bundled with Visual Studio not found: {path}\n"
            "Install 'C++ Clang tools for Windows' component in Visual Studio Installer."
        )
    return pathlib.Path(path).as_posix()


def build_platform_info(args: argparse.Namespace, generator: Generator) -> BuildPlatformInfo | None:
    if os.name == "nt":
        if generator == Generator.CMAKE_DEFAULT:
            # Platform info not required in this case
            return None
        return windows_build_platform_info(args.vs_path)
    return BuildPlatformInfo()


def build_environment(
    build_platform_info: BuildPlatformInfo | None, generator: Generator
) -> dict | None:
    if (
        os.name == "nt"
        and build_platform_info
        and build_platform_info.vs_env
        and generator in [Generator.NINJA_CLANG_CL, Generator.VS_CLANG_CL, Generator.NINJA_MSVC]
    ):
        return build_platform_info.vs_env
    return None


def valid_generators() -> list[str]:
    generators = [Generator.CMAKE_DEFAULT.value]
    if os.name == "nt":
        generators += [
            Generator.NINJA_CLANG_CL.value,
            Generator.NINJA_MSVC.value,
            Generator.VS_CLANG_CL.value,
        ]
    else:
        generators += [Generator.NINJA.value]
    return generators


def generator_options(
    generator: Generator, build_platform_info: BuildPlatformInfo | None = None
) -> dict:
    options = []
    if generator == Generator.NINJA_CLANG_CL:
        clang_cl = vs_clang_cl_path(build_platform_info)
        options += ["-G", "Ninja"]
        options += [f"-DCMAKE_C_COMPILER={clang_cl}"]
        options += [f"-DCMAKE_CXX_COMPILER={clang_cl}"]
    elif generator == Generator.NINJA_MSVC:
        options += ["-G", "Ninja"]
        options += ["-DCMAKE_C_COMPILER=cl"]
        options += ["-DCMAKE_CXX_COMPILER=cl"]
    elif generator == Generator.VS_CLANG_CL:
        assert build_platform_info is not None
        generator_name = (
            f"Visual Studio {build_platform_info.vs_version} {build_platform_info.vs_year}"
        )
        clang_cl = vs_clang_cl_path(build_platform_info)
        options += ["-G", generator_name]
        options += [f"-DCMAKE_C_COMPILER={clang_cl}"]
        options += [f"-DCMAKE_CXX_COMPILER={clang_cl}"]
    elif generator == Generator.NINJA:
        options += ["-G", "Ninja"]
    else:
        assert generator == Generator.CMAKE_DEFAULT
    return options


class BuildType(enum.Enum):
    DEBUG = "Debug"
    DEVELOP = "Develop"
    RELEASE = "Release"
    CLANGD = "Clangd"


# =================================================================================================
# region                              Dependencies.json parsing
# =================================================================================================


class _PatternValidator:
    def __init__(self, pattern: str):
        self.pattern = pattern
        self.matcher = re.compile(rf"^{pattern}$")

    # Checks if strings in a list match a given regex pattern fully
    def validate(self, title: str, strings: list[str]):
        invalid = [s for s in strings if not isinstance(s, str) or not self.matcher.fullmatch(s)]
        if invalid:
            raise ValueError(f"Invalid {title}: {invalid}. Must match pattern: {self.pattern}")


def _make_pattern_validators():
    branch_name = r"[A-Za-z0-9_.-]+"
    github_project = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
    package_name = r"[a-z][a-z0-9-]*"
    platform_name = r"(windows|linux)"
    build_type = r"(release|debug)"
    build_suffix = r"[a-z][a-z0-9-]*"
    conan_option = r"[a-z][a-z0-9-_]*=(True|False)"
    sha256_64 = r"[a-f0-9]{16}"
    sha1 = r"[a-f0-9]{40}"
    version = r"\d+(\.\d+)*(-\d+)?"
    path_component = r"[A-Za-z0-9_.-]+"
    relative_path = rf"{path_component}(/{path_component})*"

    return {
        "branch_name": _PatternValidator(branch_name),
        "platform_name": _PatternValidator(platform_name),
        "build_name": _PatternValidator(rf"({platform_name})?:{build_type}:({build_suffix})?"),
        "github_project": _PatternValidator(github_project),
        "package_name": _PatternValidator(package_name),
        "package_name_version": _PatternValidator(rf"{package_name}:{version}"),
        "package_name_version_hash": _PatternValidator(rf"{package_name}:{version}:{sha256_64}"),
        "conan_option": _PatternValidator(conan_option),
        "sha1": _PatternValidator(sha1),
        "relative_path": _PatternValidator(relative_path),
    }


_pattern_validators = _make_pattern_validators()


def _validate_pattern(validator_name: str, title: str, values: list[str]):
    validator = _pattern_validators.get(validator_name)
    assert validator
    validator.validate(title, values)


def _validate_options(title: str, value: str, options: list[str]):
    if not isinstance(value, str):
        raise TypeError(f"{title} must be a string")
    if value not in options:
        raise ValueError(f"Invalid {title}: {value}. Must be one of: {options}")


def _validate_url(title: str, url: str):
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid URL in {title}: {url}")


def _validate_list_type(title: str, value, expected_type):
    if not isinstance(value, list) or not all(isinstance(v, expected_type) for v in value):
        raise TypeError(f"{title} must be a list of {expected_type.__name__}")


def _validate_dict_type(title: str, value, expected_key_type, expected_value_type):
    if not isinstance(value, dict) or not all(
        isinstance(k, expected_key_type) and isinstance(v, expected_value_type)
        for k, v in value.items()
    ):
        raise TypeError(
            f"{title} must be a dictionary of {expected_key_type.__name__} to {expected_value_type.__name__}"
        )


# =================================================================================================
# region                                   Common classes
# =================================================================================================


@dataclass
class PackageCache:
    type: str
    platform: str
    url: str
    # Tuples: package_name:version:hash
    packages: list[str]

    @staticmethod
    def parse(json: dict) -> "PackageCache":
        package_source_types = ["github_release", "custom"]
        package_source_platforms = ["windows", "linux"]

        type = json["type"]
        platform = json["platform"]
        url = json["url"]
        packages = json.get("packages", [])

        _validate_options("package-cache.type", type, package_source_types)
        _validate_options("package-cache.platform", platform, package_source_platforms)
        _validate_url("package-cache.url", url)
        _validate_pattern("package_name_version_hash", "package-cache.packages", packages)

        return PackageCache(type, platform, url, packages)

    def matches_platform(self, platform: str) -> bool:
        return self.platform == platform


@dataclass
class ConanRecipe:
    name: str
    version: str
    options: list[str] = field(default_factory=list)
    platform: str | None = None
    platform_agnostic: bool = False

    @staticmethod
    def parse(json: dict) -> "ConanRecipe":
        if not isinstance(json, dict):
            raise TypeError("conan-recipe must be a dictionary")
        name_version = json.get("package")
        options = json.get("options", [])
        platform = json.get("platform")
        _validate_pattern("package_name_version", "conan-recipe.package", [name_version])
        platform_agnostic = json.get("platform-agnostic", False)
        name, version = name_version.split(":")
        _validate_pattern("conan_option", "conan-recipe.options", options)
        if platform:
            _validate_pattern("platform_name", "conan-recipe.platform", [platform])
        return ConanRecipe(name, version, options, platform, platform_agnostic)

    def matches_platform(self, platform: str) -> bool:
        return not self.platform or platform == self.platform

    def reference(self) -> str:
        return f"{self.name}/{self.version}"

    def package_query(self, platform: str) -> str:
        conan_platform = "Windows" if platform == "windows" else "Linux"
        pattern = "" if self.platform_agnostic else f"os={conan_platform} and arch=x86_64"
        for option in self.options:
            pattern += f" and options.{option}"
        return pattern

    def package_query_install_commands(self, platform: str) -> list[str]:
        conan_platform = "Windows" if platform == "windows" else "Linux"
        commands = []
        if not self.platform_agnostic:
            commands += ["-s", f"os={conan_platform}", "-s", "arch=x86_64"]
        for option in self.options:
            commands += ["-o", f"&:{option}"]
        return commands


@dataclass
class CMakeRecipeBuild:
    full_name: str = ""
    platform: str | None = None
    build_type: str = ""
    build_suffix: str | None = None
    cmake_options: dict[str, str] = field(default_factory=dict)
    install_files: list[str] = field(default_factory=list)

    @staticmethod
    def parse(json: dict, full_name: str) -> "CMakeRecipeBuild":
        full_name = full_name or ":release:"
        _validate_pattern("build_name", "cmake-build name", [full_name])
        platform, build_type, build_suffix = full_name.split(":")
        platform = platform or None
        build_suffix = build_suffix or None

        cmake_options = json.get("cmake-options", {})
        _validate_dict_type("cmake-build.cmake-options", cmake_options, str, str)
        install_files = json.get("install-files", [])
        _validate_list_type("cmake-build.install-files", install_files, str)
        return CMakeRecipeBuild(
            full_name, platform, build_type, build_suffix, cmake_options, install_files
        )

    def inherit_cmake_options(self, parent: "CMakeRecipeBuild"):
        for key, value in parent.cmake_options.items():
            if key not in self.cmake_options:
                self.cmake_options[key] = value

    def dir_suffix(self) -> str:
        return self.build_type + (f"_{self.build_suffix}" if self.build_suffix else "")

    def build_dir(self, package_build_dir: str) -> str:
        return os.path.join(package_build_dir, f"build_{self.dir_suffix()}")

    def install_dir(self, package_build_dir: str) -> str:
        return os.path.join(package_build_dir, f"install_{self.dir_suffix()}")


@dataclass
class CMakeRecipe:
    name: str
    version: str
    github_project: str
    source_branch: str
    source_sha1: str
    cmakelists_dir: str
    source_patches: list[str] = field(default_factory=list)
    after_checkout_commands: list[str] = field(default_factory=list)
    default_build: CMakeRecipeBuild = field(default_factory=CMakeRecipeBuild)
    builds: list[CMakeRecipeBuild] = field(default_factory=list)

    @staticmethod
    def parse(json: dict, patch_dir: str) -> "CMakeRecipe":
        if not isinstance(json, dict):
            raise TypeError("cmake-recipe must be a dictionary")
        name_version = json.get("package")
        _validate_pattern("package_name_version", "cmake-recipe.package", [name_version])
        name, version = name_version.split(":")
        github_project = json.get("github-project")
        _validate_pattern("github_project", "cmake-recipe.github-project", [github_project])
        source_branch = json.get("source-branch")
        _validate_pattern("branch_name", "cmake-recipe.source-branch", [source_branch])
        source_sha1 = json.get("source-sha1")
        _validate_pattern("sha1", "cmake-recipe.source-sha1", [source_sha1])
        source_patches = json.get("source-patches", [])
        _validate_list_type("cmake-recipe.source-patches", source_patches, str)
        source_patches = [os.path.join(patch_dir, p) for p in source_patches]
        after_checkout_commands = json.get("after-checkout-commands", [])
        _validate_list_type("cmake-recipe.after-checkout-commands", after_checkout_commands, str)
        cmakelists_dir = json.get("cmakelists-dir", ".")
        _validate_pattern("relative_path", "cmake-recipe.cmakelists-dir", [cmakelists_dir])

        default_build = CMakeRecipeBuild.parse(json, "")
        json_builds = json.get("builds", {})
        _validate_dict_type("cmake-recipe.builds", json_builds, str, object)
        builds = []
        for build_name, json_build in json_builds.items():
            build = CMakeRecipeBuild.parse(json_build, build_name)
            if not build.install_files:
                raise ValueError(f"Build '{build_name}' has no install files")
            build.inherit_cmake_options(default_build)
            builds.append(build)
        if builds and default_build.install_files:
            raise ValueError(
                "If there are multiple builds then it makes no sense to specify "
                "install-files for the default-build"
            )

        return CMakeRecipe(
            name=name,
            version=version,
            github_project=github_project,
            source_branch=source_branch,
            source_sha1=source_sha1,
            source_patches=source_patches,
            after_checkout_commands=after_checkout_commands,
            cmakelists_dir=cmakelists_dir,
            default_build=default_build,
            builds=builds,
        )

    def get_builds(self, platform: str) -> list[CMakeRecipeBuild]:
        if not self.builds:
            return [self.default_build]
        builds = []
        for build in self.builds:
            if not build.platform or build.platform == platform:
                builds.append(build)
        return builds

    def matches_platform(self, platform: str) -> bool:
        if not self.builds:
            return True
        for build in self.builds:
            if not build.platform or build.platform == platform:
                return True
        return False


@dataclass
class DependenciesJson:
    dependencies: list[str] = field(default_factory=list)
    package_caches: list[PackageCache] = field(default_factory=list)
    conan_recipes: list[ConanRecipe] = field(default_factory=list)
    cmake_recipes: list[CMakeRecipe] = field(default_factory=list)
    dependency_graph: dict[str, list[str]] = field(default_factory=dict)

    @staticmethod
    def _parse_dependency_graph(json_graph) -> dict[str, list[str]]:
        _validate_dict_type("dependency-graph", json_graph, str, list)
        _validate_pattern("package_name", "dependency-graph keys", list(json_graph.keys()))
        for name, dep_names in json_graph.items():
            _validate_list_type(f"dependency-graph.{name}", dep_names, str)
            _validate_pattern("package_name", f"dependency-graph.{name}", dep_names)
        return {name: list(dep_names) for name, dep_names in json_graph.items()}

    @staticmethod
    def _merge_dependency_graph(dst: dict[str, list[str]], src: dict[str, list[str]]):
        for name, dep_names in src.items():
            dst_dep_names = dst.setdefault(name, [])
            dst_dep_names.extend(d for d in dep_names if d not in dst_dep_names)

    @staticmethod
    def parse(file_path: str, depth=0) -> "DependenciesJson":
        with open(file_path, "r") as file:
            json_root = json.load(file)
        assert depth < 8, "Too many levels of dependencies.json includes"
        deps = json_root.get("dependencies", [])
        _validate_list_type("dependencies", deps, str)
        _validate_pattern("package_name", "dependencies", deps)
        dir_path = os.path.dirname(file_path)

        json_package_caches = json_root.get("package-caches", [])
        json_conan_recipes = json_root.get("conan-recipes", {})
        json_cmake_recipes = json_root.get("cmake-recipes", [])

        package_caches = [PackageCache.parse(js) for js in json_package_caches]
        conan_recipes = [ConanRecipe.parse(js) for js in json_conan_recipes]
        cmake_recipes = [CMakeRecipe.parse(js, dir_path) for js in json_cmake_recipes]
        dependency_graph = DependenciesJson._parse_dependency_graph(
            json_root.get("dependency-graph", {})
        )

        json_includes = json_root.get("includes", [])
        _validate_list_type("includes", json_includes, str)
        for json_include in json_includes:
            if os.path.isabs(json_include):
                raise ValueError("included dependency file path must be relative")
            include_path = os.path.abspath(os.path.join(dir_path, json_include))
            included_deps = DependenciesJson.parse(include_path, depth + 1)
            deps.extend(included_deps.dependencies)
            package_caches.extend(included_deps.package_caches)
            conan_recipes.extend(included_deps.conan_recipes)
            cmake_recipes.extend(included_deps.cmake_recipes)
            DependenciesJson._merge_dependency_graph(
                dependency_graph, included_deps.dependency_graph
            )

        deps = sorted(set(deps))
        return DependenciesJson(
            deps, package_caches, conan_recipes, cmake_recipes, dependency_graph
        )


# =================================================================================================
# region                                 CMake configuration
# =================================================================================================


@dataclass
class CMakeConfig:
    source_dir: str
    build_dir: str
    build_type: BuildType | None = BuildType.DEBUG
    generator: Generator | None = field(default_factory=default_generator)
    cmake_defines: dict = field(default_factory=dict)
    build_platform_info: BuildPlatformInfo | None = None


def configure_project(cmake_config: CMakeConfig):
    cmd = ["cmake", "--fresh"]
    cmd += generator_options(cmake_config.generator, cmake_config.build_platform_info)
    cmd += ["-S", cmake_config.source_dir, "-B", cmake_config.build_dir]
    cmd += [f"-DCMAKE_BUILD_TYPE={cmake_config.build_type.value}"]
    for key, value in cmake_config.cmake_defines.items():
        cmd.append(f"-D{key}={value}")
    print("Running CMake with command:", " ".join(cmd))
    env = build_environment(cmake_config.build_platform_info, cmake_config.generator)
    subprocess.run(cmd, env=env, check=True)


# =================================================================================================
# region                                     Package building
# =================================================================================================


@dataclass
class BuildOptions:
    platform: str = current_platform()
    clean_build: bool = False
    skip_download_source: bool = False
    generator: Generator = field(default_factory=default_generator)
    build_platform_info: BuildPlatformInfo | None = None

    @staticmethod
    def initialize(args: argparse.Namespace) -> "BuildOptions":
        self = BuildOptions()
        self.clean_build = args.clean_build
        self.skip_download_source = args.skip_download_source
        self.generator = Generator(args.generator) if args.generator else default_generator()
        self.build_platform_info = build_platform_info(args, self.generator)
        return self

    def build_environment(self) -> dict | None:
        return build_environment(self.build_platform_info, self.generator)


def get_buildable_package_names(deps: DependenciesJson, platform: str) -> list[str]:
    names = []
    for conan_recipe in deps.conan_recipes:
        if conan_recipe.matches_platform(platform):
            names.append(conan_recipe.name)

    for recipe in deps.cmake_recipes:
        if recipe.matches_platform(platform):
            names.append(recipe.name)
    return list(set(names))


def resolve_required_packages(deps: DependenciesJson, packages: list[str]) -> list[str]:
    """Returns given packages together with all of their (transitive) dependencies from
    dependency-graph. Each package is placed after all of the packages it depends on."""
    ordered = []
    visiting = set()

    def visit(name: str):
        if name in ordered:
            return
        if name in visiting:
            raise ValueError(f"Cyclic dependency-graph involving package: '{name}'")
        visiting.add(name)
        for dep_name in deps.dependency_graph.get(name, []):
            visit(dep_name)
        visiting.remove(name)
        ordered.append(name)

    for name in packages:
        visit(name)
    return ordered


def build_package(
    deps: DependenciesJson,
    name: str,
    target_dir: str,
    build_dir: str,
    options: BuildOptions,
) -> str:
    conan_recipe = find_conan_recipe(deps, name, options.platform)
    if conan_recipe:
        print(f"Building from conan recipe: {stylize_text(name, Color.DEFAULT, Style.BOLD)}")
        print(f"  Version: {conan_recipe.version}")

        packages = conan_list_local_packages(conan_recipe, options.platform)
        reference = conan_recipe.reference()
        if not packages:
            print(f"  Trying download from conan-center: {reference}")
            packages = conan_download_packages(conan_recipe, options.platform)
        if not packages:
            print(f"  Building locally: {reference}")
            conan_build_packages(conan_recipe, options.platform)
            packages = conan_list_local_packages(conan_recipe, options.platform)
        if not packages:
            print(f"  Couldn't build or download any matching packages for: {reference}")
            sys.exit(1)

        package = conan_get_best_package(packages)
        package_path = conan_get_package_path(package)

        print(f"  Installing {package.package_reference()}\n    from: {package_path}")
        copy_subdirs(target_dir, package_path, ["include", "lib", "bin"])
        print()
        return package.version

    cmake_recipe = find_cmake_recipe(deps, name, options.platform)
    if cmake_recipe:
        print(f"Building from cmake recipe: {stylize_text(name, Color.DEFAULT, Style.BOLD)}")
        print(f"  Version: {cmake_recipe.version}")
        build_cmake_package(deps, cmake_recipe, target_dir, build_dir, options)
        print()
        return cmake_recipe.version

    assert False, f"Don't know how to build package: '{name}'"


# =================================================================================================
# region                                    Building Conan pkgs
# =================================================================================================


@dataclass
class ConanPackageInfo:
    name: str
    version: str
    revision_id: str
    package_id: str
    settings: dict
    options: dict

    def package_reference(self):
        return f"{self.name}/{self.version}:{self.package_id}"


def find_conan_recipe(deps_json: DependenciesJson, name: str, platform: str) -> ConanRecipe | None:
    for conan_recipe in deps_json.conan_recipes:
        if not conan_recipe.matches_platform(platform):
            continue
        if conan_recipe.name == name:
            return conan_recipe
    return None


def conan_parse_packages_json(recipe: ConanRecipe, json_text: str) -> list[ConanPackageInfo]:
    local_cache = json.loads(json_text)["Local Cache"]
    if "error" in local_cache:
        return []
    revs = local_cache[recipe.reference()]["revisions"]
    out = []
    for rev_id in revs:
        packages = revs[rev_id]["packages"]
        for package_id in packages:
            info = packages[package_id]["info"]
            settings = info.get("settings", {})
            options = info.get("options", {})
            out.append(
                ConanPackageInfo(recipe.name, recipe.version, rev_id, package_id, settings, options)
            )
    return out


_conan_command: list[str] | None = None


def conan_find_command() -> list[str]:
    global _conan_command
    if _conan_command is None:
        if shutil.which("conan") is not None:
            _conan_command = ["conan"]
        elif importlib.util.find_spec("conan") is not None:
            _conan_command = [sys.executable, "-m", "conan"]
        else:
            print_error(
                "Conan not found. Please install conan directly, add it to PATH or"
                " install it via pip."
            )
            sys.exit(1)
    return _conan_command


class ConanException(Exception):
    pass


def conan_check_version(conan_command: list[str]):
    conan_version = None
    min_version = 2

    try:
        result = subprocess.run(conan_command + ["--version"], stdout=subprocess.PIPE, check=False)
        tokens = result.stdout.decode("utf-8").split()
        if len(tokens) >= 3 and tokens[0] == "Conan" and tokens[1] == "version":
            conan_version = [int(x) for x in tokens[2].split(".")]
    except OSError as e:
        print(f"Exception while checking conan version: {e}")

    if not conan_version:
        raise ConanException(f"Conan not found. At least version {min_version} is required.")
    if len(conan_version) < 3 or conan_version[0] < 2:
        raise ConanException(
            f"Invalid conan version: {conan_version} At least version {min_version} is required."
        )


def conan_command() -> list[str]:
    conan_command = conan_find_command()
    conan_check_version(conan_command)
    return conan_command


def conan_list_local_packages(recipe: ConanRecipe, platform: str) -> list[ConanPackageInfo]:
    command = conan_command() + ["list", "-c", "-f", "json"]
    command += [f"{recipe.reference()}:*"]
    command += ["-p", recipe.package_query(platform)]
    # print("List command: " + " ".join(command))

    result = subprocess.run(command, capture_output=True, check=False)
    if result.returncode != 0:
        print(f"Error while getting package info: {recipe.reference()}")
        sys.exit(1)
    return conan_parse_packages_json(recipe, result.stdout.decode("utf-8"))


def conan_download_packages(recipe: ConanRecipe, platform: str) -> list[ConanPackageInfo]:
    command = conan_command() + ["download", "-r", "conancenter"]
    command += [recipe.reference(), "-f", "json"]
    command += ["-p", recipe.package_query(platform)]
    # print("Download command: " + " ".join(command))

    result = subprocess.run(command, capture_output=True, check=False)
    if result.returncode != 0:
        print(f"Error while downloading dependency: {recipe.reference()}")
        sys.exit(1)
    return conan_parse_packages_json(recipe, result.stdout.decode("utf-8"))


def conan_build_packages(recipe: ConanRecipe, platform: str):
    command = conan_command() + ["install", "--requires", recipe.reference()]
    command += ["--envs-generation=false", "--build=missing", "-s", "build_type=Release"]
    command += recipe.package_query_install_commands(platform)
    print("  Build command: " + " ".join(command))

    result = subprocess.run(command, check=False)
    if result.returncode != 0:
        print(f"  Error while building dependency: {recipe.reference()}")
        print("  Build command: " + " ".join(command))
        sys.exit(1)


def conan_get_best_package(packages: list[ConanPackageInfo]) -> ConanPackageInfo:
    assert packages
    best = packages[0]
    for i in range(1, len(packages)):
        cur = packages[i]
        if cur.settings["compiler.version"] > best.settings["compiler.version"]:
            best = cur
    return best


def conan_get_package_path(info: ConanPackageInfo):
    command = conan_command() + ["cache", "path", info.package_reference()]
    result = subprocess.run(command, stdout=subprocess.PIPE, check=False)
    if result.returncode != 0:
        print(f"Error while retrieving package path for: {info.package_reference()}")
        sys.exit(1)
    return result.stdout.decode("utf-8").split()[0]


# =================================================================================================
# region                                  Building CMake pkgs
# =================================================================================================


def find_cmake_recipe(deps_json: DependenciesJson, name: str, platform: str) -> CMakeRecipe | None:
    for recipe in deps_json.cmake_recipes:
        if recipe.name == name and recipe.matches_platform(platform):
            return recipe
    return None


def is_git_repository(dir: str) -> bool:
    return os.path.isdir(os.path.join(dir, ".git"))


def github_update_source(
    github_project: str, branch: str, sha1: str, dest_dir: str, skip_download: bool = False
):
    if not skip_download:
        repo_url = f"https://github.com/{github_project}.git"

        if is_git_repository(dest_dir):
            print(f"Updating existing repository: {github_project} to branch/tag: {branch}")
            subprocess.run(["git", "fetch"], cwd=dest_dir, check=True)
            subprocess.run(["git", "checkout", "-f", branch], cwd=dest_dir, check=True)
            subprocess.run(["git", "pull", "origin", branch], cwd=dest_dir, check=True)
        else:
            print(f"Cloning repository: {github_project} branch/tag: {branch}")
            git_clone_cmd = ["git", "clone", "--branch", branch, repo_url, dest_dir]
            subprocess.run(git_clone_cmd, check=True)

    rev_parse_result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=dest_dir, check=True, stdout=subprocess.PIPE
    )
    current_sha1 = rev_parse_result.stdout.decode("utf-8").strip()

    if current_sha1 != sha1:
        print(f"Checking out specific commit: {sha1}")
        subprocess.run(["git", "checkout", sha1], cwd=dest_dir, check=True)


def configure_cmake_package(
    cmake_build: CMakeRecipeBuild,
    options: BuildOptions,
    source_dir: str,
    build_dir: str,
    install_dir: str,
    prefix_paths: list[str] | None = None,
):
    os.makedirs(build_dir, exist_ok=True)
    cmake_options = dict(cmake_build.cmake_options)
    if prefix_paths:
        if "CMAKE_PREFIX_PATH" in cmake_options:
            prefix_paths.append(cmake_options["CMAKE_PREFIX_PATH"])
        cmake_options["CMAKE_PREFIX_PATH"] = ";".join(prefix_paths)

    cmake_cmd = ["cmake", "-S", source_dir, "-DCMAKE_INSTALL_PREFIX=" + install_dir]
    cmake_cmd += [f"-D{key}={value}" for key, value in cmake_options.items()]
    cmake_cmd += [f"-DCMAKE_BUILD_TYPE={cmake_build.build_type}"]
    cmake_cmd += generator_options(options.generator, options.build_platform_info)

    print("CMake command: " + str(cmake_cmd))
    subprocess.run(cmake_cmd, cwd=build_dir, env=options.build_environment(), check=True)


def find_package_install_dir(
    deps: DependenciesJson, name: str, build: CMakeRecipeBuild, deps_build_dir: str
) -> str:
    platform = build.platform or current_platform()
    cmake_recipe = find_cmake_recipe(deps, name, platform)
    if cmake_recipe:
        # CMake packages are built in: <deps_build_dir>/<package>/
        pkg_builds = cmake_recipe.get_builds(platform)
        matching = [b for b in pkg_builds if b.dir_suffix() == build.dir_suffix()]
        matching = matching or [b for b in pkg_builds if b.build_type == build.build_type]
        pkg_build = (matching or pkg_builds)[0]
        install_dir = pkg_build.install_dir(os.path.join(deps_build_dir, name))
        if not os.path.isdir(install_dir):
            print_error(f"Package '{name}' is not built (missing: {install_dir})")
            sys.exit(1)
        return install_dir

    conan_recipe = find_conan_recipe(deps, name, platform)
    if conan_recipe:
        # Conan packages are used directly from conan cache.
        packages = conan_list_local_packages(conan_recipe, platform)
        if not packages:
            print_error(
                f"Package '{name}' is not available in local conan cache: "
                f"{conan_recipe.reference()}"
            )
            sys.exit(1)
        return conan_get_package_path(conan_get_best_package(packages))

    print_error(f"Package '{name}' has no recipe for: {platform}")
    sys.exit(1)


def build_cmake_package(
    deps: DependenciesJson,
    recipe: CMakeRecipe,
    target_dir: str,
    build_dir: str,
    options: BuildOptions,
):
    print_title(f"Building CMake package: {recipe.name}", Color.DEFAULT, Style.BOLD)

    src_sub_dir = os.path.join(build_dir, "src")
    check_commands_available(["git", "cmake"])

    print_step("Updating source code")
    github_update_source(
        recipe.github_project,
        recipe.source_branch,
        recipe.source_sha1,
        src_sub_dir,
        options.skip_download_source,
    )

    if recipe.source_patches:
        print_step("Applying patches")
    for patch_file_path in recipe.source_patches:
        print(f"Applying patch: {patch_file_path}")
        subprocess.run(["git", "apply", patch_file_path], cwd=src_sub_dir, check=True)

    if recipe.after_checkout_commands:
        print_step("Running after checkout commands")
    for cmd in recipe.after_checkout_commands:
        print(f"Running command: {cmd}")
        subprocess.run(cmd, cwd=src_sub_dir, check=True, shell=True)

    cmakelists_dir = os.path.join(src_sub_dir, *recipe.cmakelists_dir.split("/"))

    num_threads = os.cpu_count() * 2
    jobs_argument = [f"-j{num_threads}"] if num_threads > 1 else []

    # Dependencies are built in sibling directories: build/dependencies/<package>/
    deps_build_dir = os.path.dirname(os.path.abspath(build_dir))
    sub_dependencies = resolve_required_packages(deps, deps.dependency_graph.get(recipe.name, []))

    for build in recipe.get_builds(current_platform()):
        print_step(f"Configuring build: {build.full_name}")
        build_sub_dir = build.build_dir(build_dir)
        install_sub_dir = build.install_dir(build_dir)
        prefix_paths = [
            find_package_install_dir(deps, dep_name, build, deps_build_dir)
            for dep_name in sub_dependencies
        ]

        prepare_dir(build_sub_dir, options.clean_build, False)
        prepare_dir(install_sub_dir, True, False)

        configure_cmake_package(
            build, options, cmakelists_dir, build_sub_dir, install_sub_dir, prefix_paths
        )

        print_step(f"Running build: {build.full_name}")
        build_cmd = ["cmake", "--build", ".", "--config", build.build_type, "--target", "install"]
        build_cmd += jobs_argument
        print("Build command: " + str(build_cmd))
        subprocess.run(build_cmd, cwd=build_sub_dir, env=options.build_environment(), check=True)

        print_step(f"Installing files for build: {build.full_name}")
        install_files(target_dir, install_sub_dir, build.install_files or [".*"])


# =================================================================================================
# region                                   Package caches
# =================================================================================================


def get_cached_package_names(deps: DependenciesJson, platform: str) -> list[str]:
    names = []
    for cache in deps.package_caches:
        if cache.matches_platform(platform):
            for pkg in cache.packages:
                names.append(pkg.split(":")[0])
    return list(set(names))


# Returns a tuple (version, full_url, hash)
def find_package_in_caches(deps: DependenciesJson, package_name: str) -> tuple[str, str] | None:
    for cache in deps.package_caches:
        if cache.platform != current_platform():
            continue
        for pkg in cache.packages:
            name, version, hash = pkg.split(":")
            if name == package_name:
                additional_slash = "" if cache.url.endswith("/") else "/"
                return (version, f"{cache.url}{additional_slash}{name}_{version}.zip", hash)
    return None


def download_package(deps: DependenciesJson, package_name: str, deps_dir: str):
    cached_package = find_package_in_caches(deps, package_name)
    if not cached_package:
        print(f"Don't know how to download package: {package_name}")
        sys.exit(1)

    version, url, hash = cached_package
    print(f"Downloading package: {stylize_text(package_name, Color.DEFAULT, Style.BOLD)}")
    print(f"  Version: {version}")

    package_file_name = f"{package_name}_{version}.zip"
    package_file_path = os.path.join(deps_dir, package_file_name)
    if os.path.isfile(package_file_path) and compute_sha256_64(package_file_path) == hash:
        print(f"  Package already downloaded: {package_file_path}")
    else:
        print(f"  Downloading from: {url}")
        download_file_unsafe(url, package_file_path)
        downloaded_hash = compute_sha256_64(package_file_path)
        if downloaded_hash != hash:
            print_error(f"Error: downloaded file has invalid hash: {package_file_path}")
            print_error(f"File hash: {downloaded_hash} expected: {hash}")
            sys.exit(1)

    print(f"  Unpacking to: {deps_dir}")
    shutil.unpack_archive(package_file_path, deps_dir)
    print()


# =================================================================================================
# region                                     Main script
# =================================================================================================


class Help:
    """Help strings for command line arguments."""

    prog = (
        "Configures CMake/C++ projects including dependencies management "
        "(downloading, building and installation)."
    )
    commands = "Available commands:"

    # Commands
    configure = (
        "[DEFAULT] Configure CMake/C++ project by running CMake with proper settings and "
        "in an appropriate environment. Currently it's mainly useful on Windows "
        "to properly & easily setup ninja or Visual Studio-based builds."
    )
    download = "Download prebuilt packages from caches."
    build = "Build dependencies locally by using recipies or by downloading it from conan center."
    package = "Build dependency packages which can later be downloaded from package caches."
    list = "List dependencies which can be downloaded or built."
    find_vcvars = "Find and print path to vcvars64.bat."

    # Options
    deps_file = (
        "Path to the file with a list of packages to install. "
        "If not specified then dependencies.json in current directory will be used."
    )
    root_dir = (
        "Specifies root project directory in which build/ and dependencies/ subdirs "
        "will be created. If not specified then directory in which dependencies.json "
        "file is located will be used."
    )
    clean = (
        "If specified then the target directory will be cleaned before "
        "installing new libraries. When downloading all packages this is done by default."
    )
    clean_build = "Build directory will be cleaned before configuring & building."
    skip_download = "Skip downloading sources if they are already present in the source directory."
    generator = f"CMake generator and compiler set to use (default: {default_generator().value})."
    build_type = f"Build type (default: {BuildType.DEBUG.value})."
    build_dir = (
        "Target build directory (default: build-{release/develop/debug/clangd}/ "
        "depending on build type or build-vs/ for Visual Studio generator)."
    )
    defines = "CMake definitions (can be specified multiple times)."
    detach = (
        "Run configuration in a detached background process and return immediately. "
        "Output is discarded."
    )
    vs_path = (
        "Path to Visual Studio installation "
        "(optional, can be used when installed at a non-standard path)."
    )

    # Positional package selection
    download_deps = (
        "Selection of packages to download. "
        "If omitted all required dependencies will be downloaded."
    )
    build_deps = (
        "Selection of dependencies to build. "
        "If omitted all buildable dependencies will be built."
    )
    package_deps = (
        "Selection of dependencies to build and package. "
        "If omitted all buildable dependencies will be built and packaged."
    )


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="configure.py", description=Help.prog)
    sub_parsers = parser.add_subparsers(help=Help.commands, dest="command")

    configure_parser = sub_parsers.add_parser("configure", help=Help.configure)
    download_parser = sub_parsers.add_parser("download-deps", help=Help.download)
    build_parser = sub_parsers.add_parser("build-deps", help=Help.build)
    package_parser = sub_parsers.add_parser("package-deps", help=Help.package)
    list_parser = sub_parsers.add_parser("list-deps", help=Help.list)

    for sub_parser in [download_parser, build_parser, package_parser, list_parser]:
        sub_parser.add_argument("-F", "--deps-file", type=str, help=Help.deps_file)
        sub_parser.add_argument("-R", "--root-dir", type=str, help=Help.root_dir)

    for sub_parser in [download_parser, build_parser, package_parser]:
        sub_parser.add_argument("--clean", action="store_true", help=Help.clean)

    list_parser.add_argument("--downloadable-only", action="store_true")
    list_parser.add_argument("--buildable-only", action="store_true")
    list_parser.add_argument("--platform", type=str, choices=valid_platforms())

    for sub_parser in [build_parser, package_parser]:
        sub_parser.add_argument("--clean-build", action="store_true", help=Help.clean_build)
        sub_parser.add_argument(
            "--skip-download-source", action="store_true", help=Help.skip_download
        )

    for sub_parser in [build_parser, package_parser, configure_parser]:
        sub_parser.add_argument(
            "-G",
            dest="generator",
            type=str,
            choices=valid_generators(),
            default=default_generator().value,
            help=Help.generator,
        )

    build_types = [bt.value for bt in BuildType]
    configure_parser.add_argument(
        "-T",
        "--build-type",
        type=str,
        choices=build_types,
        default=BuildType.DEBUG.value,
        help=Help.build_type,
    )
    configure_parser.add_argument("-B", dest="build_dir", type=str, help=Help.build_dir)
    configure_parser.add_argument(
        "-D", action="append", dest="cmake_defines", default=[], help=Help.defines
    )
    configure_parser.add_argument("--detach", action="store_true", help=Help.detach)

    if os.name == "nt":
        find_vcvars_parser = sub_parsers.add_parser("find-vcvars", help=Help.find_vcvars)
        for sub_parser in [build_parser, package_parser, configure_parser, find_vcvars_parser]:
            sub_parser.add_argument("--vs-path", type=str, help=Help.vs_path)

    for sub_parser, help_text in [
        (download_parser, Help.download_deps),
        (build_parser, Help.build_deps),
        (package_parser, Help.package_deps),
    ]:
        sub_parser.add_argument("dependencies", nargs="*", metavar="PACKAGE", help=help_text)

    argv = sys.argv[1:]
    commands = list(sub_parsers.choices)
    if not argv or (argv[0].startswith("-") and argv[0] not in ("-h", "--help")):
        argv = ["configure"] + argv
    elif argv[0] not in commands and argv[0] not in ("-h", "--help"):
        print_error(f"Unknown command: '{argv[0]}'. Valid commands: {', '.join(commands)}")
        sys.exit(1)
    return parser.parse_args(argv)


def configure_main(args: argparse.Namespace):
    source_dir = os.path.abspath(os.getcwd())
    build_type = BuildType(args.build_type)
    generator = Generator(args.generator)
    if args.build_dir:
        build_dir = os.path.abspath(args.build_dir)
    elif generator == Generator.VS_CLANG_CL:
        # Visual Studio is a multi-config generator, so build type is not part of the dir name
        build_dir = os.path.join(source_dir, "build-vs")
    else:
        build_dir = os.path.join(source_dir, f"build-{build_type.value.lower()}")

    if args.detach:
        cmd = [sys.executable, os.path.abspath(__file__)]
        cmd += [arg for arg in sys.argv[1:] if arg != "--detach"]
        run_detached(cmd)
        print(f"Configuring {build_dir} in the background")
        return

    cmake_config = CMakeConfig(
        source_dir=source_dir,
        build_dir=build_dir,
        build_type=build_type,
        generator=generator,
        cmake_defines={k: v for k, v in (define.split("=", 1) for define in args.cmake_defines)},
        build_platform_info=build_platform_info(args, generator),
    )
    configure_project(cmake_config)


def list_deps(args: argparse.Namespace, deps_json: DependenciesJson):
    platform = args.platform or current_platform()

    downloadable_deps = sorted(get_cached_package_names(deps_json, platform))
    buildable_deps = sorted(get_buildable_package_names(deps_json, platform))

    if args.downloadable_only:
        deps = downloadable_deps
    elif args.buildable_only:
        deps = buildable_deps
    else:
        deps = {"downloadable_deps": downloadable_deps, "buildable_deps": buildable_deps}

    print(json.dumps(deps, indent=2))


def find_vcvars(args: argparse.Namespace):
    vs_path = args.vs_path or find_visual_studio_installation()
    vcvars64_path = find_vcvars64_bat(vs_path) if vs_path else None
    print(vcvars64_path if vcvars64_path else "vcvars64.bat not found.")


def dependencies_main(args: argparse.Namespace):
    deps_json_path = args.deps_file or os.path.join(os.getcwd(), "dependencies.json")
    deps_json = DependenciesJson.parse(deps_json_path)
    root_dir = args.root_dir or os.path.dirname(os.path.abspath(deps_json_path))

    if args.command == "list-deps":
        list_deps(args, deps_json)
        return

    platform = current_platform()
    downloadable_deps = get_cached_package_names(deps_json, platform)
    buildable_deps = get_buildable_package_names(deps_json, platform)
    selected_deps = args.dependencies or deps_json.dependencies
    # Selected packages together with all packages required to build them, in build order
    required_deps = resolve_required_packages(deps_json, selected_deps)
    available_deps = downloadable_deps if args.command == "download-deps" else buildable_deps
    unavailable_deps = [dep for dep in required_deps if dep not in available_deps]
    if unavailable_deps:
        print_error(f"The following requested dependencies are not available: {unavailable_deps}")
        sys.exit(1)

    deps_dir = os.path.join(root_dir, "dependencies")

    # TODO: multithreading for downloading & unpacking?
    if args.command == "download-deps":
        print_title("Downloading pre-built packages", Color.DEFAULT, Style.BOLD)
        if args.dependencies is None and args.clean is None:
            args.clean = True

        prepare_target_dir(deps_dir, args.clean)
        for dep in required_deps:
            download_package(deps_json, dep, deps_dir)

    elif args.command == "build-deps":
        print_title("Building dependencies", Color.DEFAULT, Style.BOLD)
        build_dir = os.path.join(root_dir, "build", "dependencies")
        build_options = BuildOptions.initialize(args)

        prepare_target_dir(deps_dir, args.clean)
        for dep in required_deps:
            package_build_dir = os.path.join(build_dir, dep)
            build_package(deps_json, dep, deps_dir, package_build_dir, build_options)

    elif args.command == "package-deps":
        print_title("Building dependency packages", Color.DEFAULT, Style.BOLD)
        build_dir = os.path.join(root_dir, "build", "dependencies")
        build_options = BuildOptions.initialize(args)

        prepare_dir(deps_dir, args.clean)
        download_strings = []
        for dep in required_deps:
            package_build_dir = os.path.join(build_dir, dep)
            package_target_dir = os.path.join(package_build_dir, "package")
            prepare_dir(package_target_dir, True, False)
            version = build_package(
                deps_json, dep, package_target_dir, package_build_dir, build_options
            )
            if dep not in selected_deps:
                continue
            zip_file_base = f"{dep}_{version}"
            zip_path = zip_directory(package_target_dir, os.path.join(deps_dir, zip_file_base))
            hash = compute_sha256_64(zip_path)
            download_strings.append(f"{dep}:{version}:{hash}")

        print_color("\nBuilt dependencies (name:version:hash):", Color.DEFAULT, Style.BOLD)
        for download_string in download_strings:
            print(f"  {download_string}")


def main():
    args = parse_arguments()
    if args.command == "find-vcvars":
        find_vcvars(args)
    elif args.command == "configure":
        configure_main(args)
    else:
        dependencies_main(args)


if __name__ == "__main__":
    main()
