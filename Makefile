FOUNDRY_PROFILE ?= default
FORGE ?= forge
SOLC ?= 0.8.35
ANVIL ?= anvil
CAST ?= cast
PYTHON ?= python3

.PHONY: install-toolchain contracts-build contracts-test contracts-gas contracts-gas-check contracts-ci contracts-clean offchain-test offchain-demo experiments-test experiments-python experiments-contract experiments-quick experiments-paper experiments-plots

install-toolchain:
	bash ./scripts/install_toolchain.sh

# EIP-170 applies to deployed contracts. Foundry helper scripts run locally.
contracts-build:
	FOUNDRY_PROFILE=$(FOUNDRY_PROFILE) $(FORGE) build --use $(SOLC) --sizes contracts/src

contracts-test:
	FOUNDRY_PROFILE=$(FOUNDRY_PROFILE) $(FORGE) test --use $(SOLC) -vvv

contracts-gas:
	FOUNDRY_PROFILE=$(FOUNDRY_PROFILE) $(FORGE) snapshot --use $(SOLC)

contracts-gas-check:
	FOUNDRY_PROFILE=$(FOUNDRY_PROFILE) $(FORGE) snapshot --use $(SOLC) --check

contracts-ci:
	FOUNDRY_PROFILE=ci $(FORGE) build --use $(SOLC) --sizes contracts/src
	FOUNDRY_PROFILE=ci $(FORGE) test --use $(SOLC) -vvv

contracts-clean:
	$(FORGE) clean

offchain-test:
	$(PYTHON) -m unittest discover -s tests -p 'test_*.py'

offchain-demo:
	ANVIL=$(ANVIL) FORGE=$(FORGE) CAST=$(CAST) $(PYTHON) -m offchain.client.local_demo --output results/local_workflow

experiments-test:
	$(PYTHON) -m unittest tests.test_experiments -v

experiments-python:
	$(PYTHON) -u -m experiments --profile quick --only e1,e2,e3,e4,e5,e7

experiments-contract:
	ANVIL=$(ANVIL) FORGE=$(FORGE) CAST=$(CAST) $(PYTHON) -u -m experiments --profile quick --only e6,e8

experiments-quick:
	ANVIL=$(ANVIL) FORGE=$(FORGE) CAST=$(CAST) $(PYTHON) -u -m experiments --profile quick

experiments-paper:
	ANVIL=$(ANVIL) FORGE=$(FORGE) CAST=$(CAST) $(PYTHON) -u -m experiments --profile paper

experiments-plots:
	$(PYTHON) -m experiments.plots --input results/experiments/paper --output results/experiments/paper/figures

.PHONY: smoke check-regions verify-quick verify-paper reference-plots reproduce

# The first check has no network or third-party dependencies.
smoke:
	$(PYTHON) -u -m experiments --profile paper --only e1,e3,e4 --output results/experiments/bounds
	$(PYTHON) scripts/verify_results.py results/experiments/bounds --only e1,e3,e4

check-regions:
	$(PYTHON) -m scripts.check_regions

verify-quick:
	$(PYTHON) scripts/verify_results.py results/experiments/quick

verify-paper:
	$(PYTHON) scripts/verify_results.py results/experiments/paper

reference-plots:
	$(PYTHON) -m experiments.plots --input reference --output results/reference-figures

reproduce: experiments-paper
	$(MAKE) verify-paper
	$(MAKE) experiments-plots

.PHONY: check-contention
check-contention:
	$(PYTHON) -u -m scripts.check_contention
