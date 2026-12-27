<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# Credits

Upstream sources whose skills this library adapts, with the pinned commit each
adaptation reads. One row per upstream repository; each skill's `ORIGIN.md`
names the exact path and commit.

Some skills also carry passages written here after reading other packs. No text
was copied; the header of each patch in `tools/skill-patches/` names the pack, the
commit read and its licence. These packs are
<https://github.com/addyosmani/agent-skills> (MIT),
<https://github.com/aws/agent-toolkit-for-aws> (Apache-2.0),
<https://github.com/Gentleman-Programming/engram> (MIT) and
<https://github.com/mvanhorn/last30days-skill> (MIT).

| Upstream | Licence | Skills taken |
| --- | --- | --- |
| <https://github.com/avelikiy/great_cto> | MIT | `pre-mortem`, `skeptical-triage` |
| <https://github.com/chernistry/bernstein> | Apache-2.0 | `bernstein-run` |
| <https://github.com/Enreign/progressive-estimation> | MIT | `progressive-estimation` |
| <https://github.com/hyhmrright/brooks-lint> | MIT | `brooks-review` |
| <https://github.com/K-Dense-AI/scientific-agent-skills> | MIT | `battery-modeling`, `bgpt-paper-search`, `cellprofiler`, `dhdna-profiler`, `experimental-design`, `mageck`, `peer-review`, `pycalphad` |
| <https://github.com/mims-harvard/ToolUniverse> | Apache-2.0 | `scientific-problem-selection` |
| <https://github.com/obra/superpowers> | MIT | `subagent-driven-development`, `systematic-debugging`, `verification-before-completion`, `writing-plans`, `writing-skills` |
| <https://github.com/thecsdoctor/brendangregg-use-tsa-skill> | MIT | `brendangregg-use-tsa` |
| <https://github.com/wshobson/agents> | MIT | `architecture-decision-records`, `postmortem-writing` |
| <https://github.com/yujiachen-y/codebase-recon-skill> | MIT | `codebase-recon` |
| <https://github.com/affaan-m/ecc> | Apache-2.0, MIT | `accessibility`, `agent-runtime-gateway-smoke-test`, `agent-security-hardening`, `agent-sort`, `android-clean-architecture`, `api-connector-builder`, `automation-audit-ops`, `backend-patterns`, `benchmark-methodology`, `benchmark-optimization-loop`, `brand-voice`, `carrier-relationship-management`, `change-impact`, `cisco-ios-patterns`, `compose-multiplatform-patterns`, `connections-optimizer`, `context-budget`, `contract-first`, `conventional-commit-review`, `council-multi-model`, `counterparty-channel-discipline`, `cpp-testing`, `dashboard-builder`, `data-throughput-accelerator`, `dev-team`, `documentation-lookup`, `dynamic-workflow-mode`, `ecc-guide`, `ecc-tools-cost-audit`, `email-ops`, `error-handling`, `esign-field-placement`, `evm-token-decimals`, `fastapi-patterns`, `finance-billing-ops`, `frontend-a11y`, `frontend-patterns`, `google-workspace-ops`, `hermes-imports`, `hexagonal-architecture`, `hipaa-compliance`, `homelab-network-readiness`, `homelab-network-setup`, `homelab-pihole-dns`, `homelab-vlan-segmentation`, `homelab-wireguard-vpn`, `i18n-sync`, `ito-baskets`, `ito-compute`, `ito-inference`, `ito-training`, `kotlin-coroutines-flows`, `laravel-patterns`, `laravel-verification`, `latency-critical-systems`, `llm-trading-agent-security`, `mailtrap-email-integration`, `make-interfaces-feel-better`, `manim-video`, `messages-ops`, `motion-advanced`, `motion-foundations`, `motion-patterns`, `mybatis-patterns`, `mysql-patterns`, `nanoclaw-repl`, `nasiko-control-plane`, `nestjs-patterns`, `netmiko-ssh-automation`, `network-bgp-diagnostics`, `network-config-validation`, `network-interface-health`, `nextjs-turbopack`, `nodejs-keccak256`, `nutrient-document-processing`, `nuxt4-patterns`, `operator-approval-loop`, `orch-add-feature`, `orch-build-mvp`, `orch-change-feature`, `orch-fix-defect`, `orch-refine-code`, `parallel-execution-optimizer`, `plan-canvas`, `prediction-market-oracle-research`, `prediction-market-risk-review`, `product-capability`, `prompt-caching-strategy`, `rails-patterns`, `recursive-decision-ledger`, `research-ops`, `safety-guard`, `scientific-db-pubmed-database`, `scientific-db-uspto-database`, `scientific-thinking-literature-review`, `scientific-thinking-scholar-evaluation`, `security-bounty-hunter`, `skill-host-compat`, `skill-scout`, `social-graph-ranker`, `springboot-security`, `swift-protocol-di-testing`, `team-agent-orchestration`, `terminal-ops`, `ui-demo` |
| <https://github.com/anthropics/skills> | Apache-2.0 | `academy-guide`, `discernment-nudge` |
| <https://github.com/microsoft/skills> | MIT | `applicationinsights-web-ts`, `azure-advisor-actionability`, `azure-eventhub-java`, `azure-local`, `azure-local-multi-rack`, `azure-storage-blob-java`, `wiki-changelog`, `wiki-qa` |
| <https://github.com/sickn33/agentic-awesome-skills> | Apache-2.0, CC-BY-4.0, CC0-1.0, MIT, MIT-0 | `aas-compose-stack`, `aas-discover`, `aas-review-stack`, `agenttrace-session-audit`, `ai-logo-maker`, `ai-multilingual-dubbing`, `ai-photo-restyler`, `ai-podcast-voiceover`, `api-contract-testing`, `artifact-yylo`, `atlas-cloud-media`, `audit-logging`, `aws-cloudtrail`, `azure-monitor-audit`, `beatra`, `beatra-ai-video-studio`, `before-you-build`, `brain-to-docs`, `browser-extension-launch`, `business-continuity`, `buywhere-product-catalog`, `codex-subagent`, `compile-knowledge`, `deep-research-framework`, `define-my-content-pillars`, `delegating-to-agents`, `diagnose-android-overheating`, `ditto`, `draft-my-comments`, `dsh-deepread`, `ecommerce-listing-image-set`, `equibles`, `famulor-skill`, `feature-tracking`, `fedramp-compliance`, `five-axis-code-review`, `git-commit-message`, `glasser`, `graceful-shutdown`, `hipaa-compliance-sickn33`, `idea-autopsy`, `incident-management`, `invokely-statistics`, `iso27001-compliance`, `jet-browser`, `laravel-development-workflow`, `markstream-angular`, `markstream-migration`, `markstream-nuxt`, `markstream-react`, `markstream-svelte`, `markstream-vue`, `markstream-vue2`, `markstream-vue2-cli`, `markstream-vue2-vite`, `md2video-audio`, `mdpr-skill`, `meeting-notes`, `muapi-media`, `music-generation-studio`, `nexrad-mosaic-access`, `nexrad-product-access`, `noaa-radar-satellite-fetching`, `openclaw-deployment-hardening`, `optim-agent`, `orchestrate`, `outreachagent`, `parallel-search-mcp`, `pci-dss-compliance`, `pi-web-search`, `plan-ledger-tasks-yylo`, `poster-design-studio`, `pre-release-review`, `pre-ship-gate`, `product-photo-studio`, `production-runtime-certification`, `radar-satellite-analysis`, `repo-maintainer`, `repurpose-into-a-post`, `research-prompt`, `resumable-implementation-contracts`, `same-idea-both-platforms`, `security-automation`, `seo-drift`, `serply-search-mcp`, `setup-help`, `shopify-review-triage`, `skeleton-first`, `skill-porter`, `skill-security-audit`, `soc2-compliance`, `spec-driven-loop`, `sshepherd`, `suno-lyrics-to-song`, `taisly-social-media-posting`, `talking-avatar-video`, `tech-writing-proofread`, `tokenleak`, `trading-ledger`, `tree-ring-memory`, `turn-this-into-a-thread`, `understand-project-yylo`, `unslop`, `unsloth-finetuning`, `upstash-redis`, `video-router`, `viral-video-teardown-remake`, `voice-cloning-studio`, `voiceover-narration-studio`, `warehouse`, `weather-data-lifecycle-management`, `weather-data-reproducibility`, `weather-model-data-fetching`, `weather-model-run-discovery`, `weather-observation-fetching`, `weather-pipeline-performance-diagnosis`, `what-could-break`, `why-did-this-post-flop`, `wiki-builder`, `wiki-yylo`, `workflow-yylo`, `write-in-my-voice`, `youtube-transcript-skills` |
| <https://github.com/vercel-labs/skills> | MIT | `pr-labeling`, `triage` |
| <https://github.com/awesome-skills/code-review-skill> | MIT | `code-review-skill` |
| <https://github.com/awesome-skills/align-goals> | MIT | `align-goals` |
| <https://github.com/awesome-skills/create-html-deck> | MIT | `create-html-deck` |
| <https://github.com/awesome-skills/first-principles-skill> | MIT | `first-principles-skill` |
| <https://github.com/awesome-skills/github-repo-insights> | MIT | `github-repo-insights` |
| <https://github.com/awesome-skills/loop-finder-skill> | MIT | `loop-finder-skill` |
| <https://github.com/awesome-skills/memex> | MIT | `memex` |
