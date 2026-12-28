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

"""CLI Analytics cost of sessions whose CLI sent the model prices it used
(``price_meta``): the session is priced at them, and at the platform catalog when they
cannot be used. A session is never lost because of the prices it carries."""

from datetime import timedelta

import pytest
from hamcrest import assert_that, close_to, empty, equal_to

from codemie_test_harness.tests.test_data.cli_analytics_test_data import (
    COST_TOLERANCE,
    session_catalog_cost,
)
from codemie_test_harness.tests.test_data.cli_price_meta_test_data import (
    EVERY_RATE,
    UNKNOWN_MODEL_MAX_PRICE,
    UNUSED_PRICE_META_CASES,
    USED_PRICE_META_CASES,
    cli_rates,
    flat_rates,
    get_price_meta_case_seeds,
    get_repricing_seed,
    get_unknown_model_seed,
    price_meta,
    scaled,
    with_second_request,
)


@pytest.fixture(scope="module")
def price_meta_sessions(ingest_cli_sessions, cache_cost_model):
    """One session per price list case, keyed by case id. Only sent: each test waits for
    its own session, so a session that is lost fails its own case and no other."""
    seeds = get_price_meta_case_seeds(*cache_cost_model)
    ingest_cli_sessions(seeds)
    return {seed.key: seed for seed in seeds}


@pytest.fixture(scope="module")
def cli_prices_in_use(analytics_utils, price_meta_sessions, cache_cost_model):
    """Stops a test that expects the catalog price where the backend uses no CLI prices
    at all: it would pass there without checking anything."""
    seed = price_meta_sessions[EVERY_RATE.id]
    expected = session_catalog_cost(seed, cli_rates(cache_cost_model[1]))
    assert_that(
        analytics_utils.wait_for_cli_session(seed.session_id).cost_usd,
        close_to(expected, COST_TOLERANCE),
        "setup: the backend does not price a session at the prices its CLI sent; it may "
        "be a version without them, or have them switched off",
    )


@pytest.mark.cli_analytics
@pytest.mark.api
@pytest.mark.parametrize(
    "case", [pytest.param(case, id=case.id) for case in USED_PRICE_META_CASES]
)
def test_session_costs_its_tokens_at_the_prices_its_cli_sent(
    analytics_utils, cache_cost_model, price_meta_sessions, case
):
    """A session is priced at the prices its CLI sent, each kind of token at its own, and
    not at the catalog price of its model."""
    _, catalog = cache_cost_model
    seed = price_meta_sessions[case.id]

    session = analytics_utils.wait_for_cli_session(seed.session_id)

    assert_that(
        session.cost_usd,
        close_to(session_catalog_cost(seed, cli_rates(catalog)), COST_TOLERANCE),
        f"cost of session {seed.session_id} of {seed.model}",
    )


@pytest.mark.cli_analytics
@pytest.mark.api
@pytest.mark.parametrize(
    "case", [pytest.param(case, id=case.id) for case in UNUSED_PRICE_META_CASES]
)
def test_session_with_unusable_cli_prices_costs_its_tokens_at_catalog(
    analytics_utils, cache_cost_model, price_meta_sessions, cli_prices_in_use, case
):
    """A session whose CLI prices are malformed, too large, of another model or far from
    the catalog keeps all its tokens and costs them at the catalog price."""
    _, catalog = cache_cost_model
    seed = price_meta_sessions[case.id]

    session = analytics_utils.wait_for_cli_session(seed.session_id)

    assert_that(
        (
            session.input_tokens,
            session.output_tokens,
            session.cache_read_tokens,
            session.cache_creation_tokens,
        ),
        equal_to(
            (
                seed.input_tokens,
                seed.output_tokens,
                seed.cache_read_tokens,
                seed.cache_creation_tokens,
            )
        ),
        f"tokens of session {seed.session_id}",
    )
    assert_that(
        session.cost_usd,
        close_to(session_catalog_cost(seed, catalog), COST_TOLERANCE),
        f"cost of session {seed.session_id} of {seed.model}",
    )


@pytest.mark.cli_analytics
@pytest.mark.api
def test_model_missing_from_catalog_is_priced_by_cli_prices_up_to_the_limit(
    analytics_utils, seed_cli_sessions
):
    """A model the catalog does not know costs what its CLI says, up to the highest price
    per token accepted without a catalog price to compare with."""
    seed = get_unknown_model_seed(UNKNOWN_MODEL_MAX_PRICE)
    seed = seed_cli_sessions([seed])[seed.key]

    session = analytics_utils.wait_for_cli_session(seed.session_id)

    assert_that(
        session.cost_usd,
        close_to(
            session_catalog_cost(seed, flat_rates(UNKNOWN_MODEL_MAX_PRICE)),
            COST_TOLERANCE,
        ),
        f"cost of session {seed.session_id} of {seed.model}",
    )
    assert_that(
        analytics_utils.get_cli_session_unpriced_models(seed.session_id), empty()
    )


@pytest.mark.cli_analytics
@pytest.mark.api
def test_model_missing_from_catalog_is_unpriced_above_the_limit(
    analytics_utils, seed_cli_sessions, cli_prices_in_use
):
    """A model the catalog does not know, at a CLI price above the highest one accepted,
    is reported as unpriced and adds no cost."""
    seed = get_unknown_model_seed(UNKNOWN_MODEL_MAX_PRICE * 1.1)
    seed = seed_cli_sessions([seed])[seed.key]

    session = analytics_utils.wait_for_cli_session(seed.session_id)

    assert_that(session.cost_usd, equal_to(0), f"cost of {seed.session_id}")
    assert_that(
        analytics_utils.get_cli_session_unpriced_models(seed.session_id),
        equal_to([seed.model]),
    )


@pytest.mark.cli_analytics
@pytest.mark.api
@pytest.mark.timeout(600)
def test_cli_prices_sent_later_reprice_the_session(
    analytics_utils,
    cli_analytics_project,
    cache_cost_model,
    seed_cli_sessions,
    ingest_cli_events,
):
    """A session priced at the catalog is re-priced when its CLI sends prices with a
    later summary, and again when a newer summary brings other prices."""
    model, catalog = cache_cost_model
    seed = get_repricing_seed(model)
    seed_cli_sessions([seed])
    catalog_cost = session_catalog_cost(seed, catalog)
    assert_that(
        analytics_utils.wait_for_cli_session(seed.session_id).cost_usd,
        close_to(catalog_cost, COST_TOLERANCE),
        "cost before the CLI sent its prices",
    )

    first_prices, newer_prices = scaled(catalog, 2), scaled(catalog, 3)
    first_cost = session_catalog_cost(seed, first_prices)
    newer_cost = session_catalog_cost(seed, newer_prices)

    ingest_cli_events(
        seed,
        seed.summary_events(
            cli_analytics_project,
            after=timedelta(minutes=5),
            price_meta=price_meta(model, first_prices),
        ),
    )
    assert_that(
        analytics_utils.wait_for_cli_session_cost(
            seed.session_id, first_cost, COST_TOLERANCE
        ),
        close_to(first_cost, COST_TOLERANCE),
        "cost after the first summary with prices",
    )

    ingest_cli_events(
        seed,
        seed.summary_events(
            cli_analytics_project,
            after=timedelta(minutes=10),
            price_meta=price_meta(model, newer_prices),
        ),
    )
    assert_that(
        analytics_utils.wait_for_cli_session_cost(
            seed.session_id, newer_cost, COST_TOLERANCE
        ),
        close_to(newer_cost, COST_TOLERANCE),
        "cost after a newer summary with other prices",
    )


@pytest.mark.cli_analytics
@pytest.mark.api
@pytest.mark.timeout(600)
@pytest.mark.parametrize(
    "resent_factor",
    [
        pytest.param(2, id="first_request_resent_unchanged"),
        pytest.param(3, id="first_request_resent_with_other_prices"),
    ],
)
def test_later_request_without_prices_keeps_the_cli_prices(
    analytics_utils,
    cli_analytics_project,
    cache_cost_model,
    seed_cli_sessions,
    ingest_cli_events,
    resent_factor,
):
    """The prices a CLI sent with its first request also price a later request that
    carries none, and sending the first request again does not change them, whatever
    prices the copy carries."""
    model, catalog = cache_cost_model
    seed = get_repricing_seed(model, price_meta(model, cli_rates(catalog)))
    seed_cli_sessions([seed])
    assert_that(
        analytics_utils.wait_for_cli_session(seed.session_id).cost_usd,
        close_to(session_catalog_cost(seed, cli_rates(catalog)), COST_TOLERANCE),
        "cost of the first request",
    )

    grown = with_second_request(seed)
    grown.price_meta = price_meta(model, scaled(catalog, resent_factor))
    ingest_cli_events(grown, grown.events(cli_analytics_project))

    session = analytics_utils.wait_for_cli_session_input_tokens(
        seed.session_id, grown.input_tokens
    )
    assert_that(
        session.cost_usd,
        close_to(session_catalog_cost(grown, cli_rates(catalog)), COST_TOLERANCE),
        "cost of both requests",
    )
