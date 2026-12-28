# Copyright 2026 EPAM Systems, Inc. (“EPAM”)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The model prices a CLI sends with a session (``price_meta``), and sessions that carry
them. The backend prices a session at them, for the models they list, unless they are
malformed or too far from its own catalog: then it uses the catalog."""

import json
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields, replace
from datetime import timedelta

from codemie_test_harness.tests.test_data.cli_analytics_test_data import (
    MEMBER,
    NO_PRICE_META,
    CatalogRates,
    CliSessionSeed,
    seed_day_start,
)

# The largest price list the backend keeps, in bytes of compact JSON.
MAX_PRICE_META_BYTES = 16 * 1024
# How far from that limit the size cases stay. JSON writers spell small prices differently
# (2e-06 here, 2e-6 on the server), so the two sides count a few bytes apart.
SIZE_MARGIN = 64
# The highest price per token it accepts for a model its catalog has no price for.
UNKNOWN_MODEL_MAX_PRICE = 0.001


def scaled(rates: CatalogRates, factor: float) -> CatalogRates:
    """Every rate times ``factor``."""
    return CatalogRates(**{kind: rate * factor for kind, rate in asdict(rates).items()})


def flat_rates(price: float) -> CatalogRates:
    """The same price for every kind of token."""
    return CatalogRates(**{kind.name: price for kind in fields(CatalogRates)})


def cli_rates(catalog: CatalogRates) -> CatalogRates:
    """The prices the CLI sends in these tests: twice the catalog's, so a session's cost
    shows which of the two priced it, and well within the accepted factor of ten."""
    return scaled(catalog, 2)


def price_meta(model: str, rates: CatalogRates) -> dict:
    """A valid price list of one model, as the CLI builds it."""
    return {
        "version": 1,
        "source": "litellm",
        "source_date": seed_day_start().date().isoformat(),
        "models": {model: asdict(rates)},
    }


def _with_rate(meta: dict, kind: str, value: object) -> dict:
    """The price list with one rate of its model replaced."""
    ((model, rates),) = meta["models"].items()
    return {**meta, "models": {model: {**rates, kind: value}}}


def _padded(meta: dict, size: int) -> dict:
    """The price list padded to ``size`` bytes of compact JSON."""
    padded = {**meta, "padding": ""}
    missing = size - len(json.dumps(padded, separators=(",", ":")).encode())
    return {**padded, "padding": "x" * missing}


@dataclass(frozen=True)
class PriceMetaCase:
    """A price list to send with a session of a catalog model: ``build`` makes it from the
    model and its catalog rates."""

    id: str
    build: Callable[[str, CatalogRates], object]


def _valid(model: str, catalog: CatalogRates) -> dict:
    return price_meta(model, cli_rates(catalog))


EVERY_RATE = PriceMetaCase("every_rate", _valid)

# The session costs its tokens at the prices sent.
USED_PRICE_META_CASES = [
    EVERY_RATE,
    PriceMetaCase(
        "just_under_size_limit",
        lambda m, c: _padded(_valid(m, c), MAX_PRICE_META_BYTES - SIZE_MARGIN),
    ),
]

# The session costs its tokens at the catalog price. In each malformed list the prices
# that can be read are twice the catalog's, so using a part of it would show.
UNUSED_PRICE_META_CASES = [
    PriceMetaCase("json_null", lambda m, c: None),
    PriceMetaCase("text", lambda m, c: json.dumps(_valid(m, c))),
    PriceMetaCase(
        "models_is_a_list",
        lambda m, c: {**_valid(m, c), "models": [{m: asdict(cli_rates(c))}]},
    ),
    PriceMetaCase(
        "price_is_text",
        lambda m, c: _with_rate(_valid(m, c), "output", str(cli_rates(c).output)),
    ),
    PriceMetaCase(
        "price_is_negative",
        lambda m, c: _with_rate(_valid(m, c), "output", -cli_rates(c).output),
    ),
    PriceMetaCase(
        "price_is_boolean", lambda m, c: _with_rate(_valid(m, c), "output", True)
    ),
    PriceMetaCase(
        "bad_price_of_another_model",
        lambda m, c: {
            **_valid(m, c),
            "models": {**_valid(m, c)["models"], "autotest-other": {"input": "free"}},
        },
    ),
    PriceMetaCase(
        "just_over_size_limit",
        lambda m, c: _padded(_valid(m, c), MAX_PRICE_META_BYTES + SIZE_MARGIN),
    ),
    PriceMetaCase(
        "only_another_model",
        lambda m, c: price_meta("autotest-other", cli_rates(c)),
    ),
    PriceMetaCase("twenty_times_dearer", lambda m, c: price_meta(m, scaled(c, 20))),
    PriceMetaCase(
        "twenty_times_cheaper", lambda m, c: price_meta(m, scaled(c, 1 / 20))
    ),
    PriceMetaCase(
        "one_price_twenty_times_dearer",
        lambda m, c: _with_rate(_valid(m, c), "output", c.output * 20),
    ),
]


def _session(key: str, hour: int, model: str, **extra) -> CliSessionSeed:
    """A hooks-only session with tokens of every kind, so each rate is part of its cost."""
    return CliSessionSeed(
        key=key,
        started_at=seed_day_start() + timedelta(hours=hour),
        input_tokens=1000,
        output_tokens=500,
        cache_read_tokens=30000,
        cache_creation_5m_tokens=4000,
        cache_creation_1h_tokens=2000,
        model=model,
        **extra,
    )


def get_price_meta_case_seeds(
    model: str, catalog: CatalogRates
) -> list[CliSessionSeed]:
    """One session per case, keyed by the case id."""
    return [
        _session(case.id, 10, model, price_meta=case.build(model, catalog))
        for case in USED_PRICE_META_CASES + UNUSED_PRICE_META_CASES
    ]


def get_unknown_model_seed(price: float) -> CliSessionSeed:
    """A session of a model no catalog knows, whose CLI sent ``price`` for every token."""
    model = f"autotest-unpriced-{uuid.uuid4().hex[:8]}"
    return _session(
        f"unknown_model_at_{price}",
        11,
        model,
        price_meta=price_meta(model, flat_rates(price)),
    )


def get_repricing_seed(
    model: str, price_list: object = NO_PRICE_META
) -> CliSessionSeed:
    """A session a test sends more events of. Its key is unique, so a rerun of the test
    starts from a new session."""
    return _session(
        f"repriced_{uuid.uuid4().hex[:8]}", 12, model, price_meta=price_list
    )


def with_second_request(seed: CliSessionSeed) -> CliSessionSeed:
    """The same session with one more request, equal to its first: the first is sent again
    under the id it had, and only the first carries the price list."""
    return replace(
        seed,
        requests=2,
        input_tokens=2 * seed.input_tokens,
        output_tokens=2 * seed.output_tokens,
        cache_read_tokens=2 * seed.cache_read_tokens,
        cache_creation_5m_tokens=2 * seed.cache_creation_5m_tokens,
        cache_creation_1h_tokens=2 * seed.cache_creation_1h_tokens,
    )


CLI_PRICED = "cli_priced"
CATALOG_PRICED = "catalog_priced"
UNPRICED = "unpriced"


def get_mixed_pricing_seeds(model: str, catalog: CatalogRates) -> list[CliSessionSeed]:
    """The owner's session priced by its CLI's prices and one nothing can price, and the
    member's session priced by the catalog."""
    return [
        _session(CLI_PRICED, 13, model, price_meta=_valid(model, catalog)),
        _session(CATALOG_PRICED, 14, model, user=MEMBER),
        _session(UNPRICED, 15, f"autotest-unpriced-{uuid.uuid4().hex[:8]}"),
    ]
