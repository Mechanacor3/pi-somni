"""The package's optional parts (embeddings, privacy, amnesia, ...), imported when first used."""

import pathlib
import sys


def _action_module():
    root = str(pathlib.Path(__file__).resolve().parents[2])
    if root not in sys.path:
        sys.path.insert(0, root)
    from somni import actions
    return actions


def _embed_module():
    _action_module()  # puts the package on sys.path
    from somni import embed
    return embed


def _privacy_module():
    _action_module()  # puts the package on sys.path
    from somni import privacy
    return privacy


def _amnesia_module():
    _action_module()  # puts the package on sys.path
    from somni import amnesia
    return amnesia


def _claimcheck_module():
    _action_module()  # puts the package on sys.path
    from somni import claimcheck
    return claimcheck


def _trace_module():
    _action_module()  # puts the package on sys.path
    from somni import trace
    return trace


def _share_module():
    _action_module()  # puts the package on sys.path
    from somni import share
    return share


def _keen_module():
    _action_module()  # puts the package on sys.path
    from somni import keen
    return keen
