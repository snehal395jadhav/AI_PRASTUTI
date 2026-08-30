"""Prastuti AI 3.0 — Agentic Presentation Intelligence Platform."""

from __future__ import annotations

import base64
import json
import os
from copy import deepcopy
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any
from uuid import uuid4

import streamlit as st
from pydantic import ValidationError

from modules.agent_workflow import PresentationWorkflow
from modules.deck_generator import evidence_score, validate_brief
from modules.design_intelligence import PRESETS, advance_design_variant, generate_theme, merge_theme, validate_theme
from modules.evaluation import evaluate_presentation
from modules.model_router import ModelConfig, ModelRouter
from modules.models import OutlineItem, Presentation, PresentationPlan, Slide, ThemeConfig, new_id
from modules.pptx_export import make_pptx
from modules.presentation_planner import create_plan, recommend_slide_count
from modules.rag_engine import KnowledgeBase
from modules.repository import Repository
from modules.research import search_crossref
from modules.sample_data import DEMO_BRIEFS
from modules.studio import (
    LAYOUTS,
    add_slide,
    apply_copilot,
    cycle_slide_layout,
    delete_slide,
    duplicate_slide,
    move_slide,
    pitch_coach,
    refresh_design,
    regenerate_slide,
    resize_presentation,
)
from modules.template_inspector import inspect_pptx
from modules.tts import generate_speech
from modules.ui import slide_preview_html, theme_css


st.set_page_config(page_title="Prastuti AI 3.0", page_icon="◈", layout="wide", initial_sidebar_state="expanded")


@st.cache_resource
def resources() -> tuple[Repository, KnowledgeBase]:
    repository = Repository()
    return repository, KnowledgeBase(repository)


repo, knowledge_base = resources()


def initialize_state() -> None:
    expanded = {
        "project_title": "", "problem_id": "", "problem_title": "", "organization": "",
        "theme": "", "project_theme": "", "industry": "", "category": "",
        "team_name": "", "team_id": "", "team_members": "", "audience": "",
        "project_domain": "", "solution": "", "technical_approach": "",
        "feasibility": "", "impact": "", "sources": "", "footer": "",
        "template_summary": "No template supplied", "presentation_type": "Custom",
        "duration_minutes": 10, "presentation_mode": "AI Decide",
        "enable_external_research": False,
    }
    defaults = {
        "brief": expanded,
        "project_id": f"project_{uuid4().hex[:10]}",
        "plan": None,
        "plan_approved": False,
        "presentation": None,
        "selected_slide": 0,
        "workflow_events": [],
        "workflow_warnings": [],
        "workflow_changes": [],
        "documents": [],
        "research_results": [],
        "undo_stack": [],
        "redo_stack": [],
        "theme_mode": "AI Theme",
        "theme_preference": None,
        "brand_kit": {"organization_name": expanded.get("organization", ""), "footer": "", "logo_position": "Top right", "logos": {}},
        "generation_source": "Not generated",
        "settings": {
            "provider": "OpenRouter",
            "api_key": "",
            "model": "openai/gpt-oss-20b",
            "max_revision_iterations": 1,
        },
        "slide_count_choice": "AI Decide",
        "custom_slide_count": 12,
        "viva_index": 0,
        "viva_scores": [],
        "play_slide": 0,
        "play_auto": False,
        "tts_audio": None,
        "tts_meta": None,
        "brief_scaffolded_fields": [],
        "pending_navigation": None,
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value
    if "generic_workspace_v1" not in st.session_state:
        previous = st.session_state.brief
        if previous.get("project_title") == "JalSetu AI" and previous.get("organization") == "Demonstration brief":
            st.session_state.brief = expanded.copy()
            st.session_state.plan = None
            st.session_state.plan_approved = False
            st.session_state.presentation = None
        st.session_state.generic_workspace_v1 = True


initialize_state()

if st.session_state.pending_navigation:
    st.session_state.main_navigation = st.session_state.pending_navigation
    st.session_state.pending_navigation = None

WORKSPACES = ["Create Project", "Presentation Studio", "AI Intelligence"]
if "landing_v3_initialized" not in st.session_state:
    st.session_state.main_navigation = "Home"
    st.session_state.landing_v3_initialized = True


def sync_side_navigation() -> None:
    pass


def navigate_to(target: str) -> None:
    """Navigate from a widget callback before the next Streamlit render."""
    st.session_state.main_navigation = target


def current_theme() -> ThemeConfig:
    if st.session_state.presentation:
        return st.session_state.presentation.theme
    if st.session_state.theme_preference:
        return ThemeConfig.model_validate(st.session_state.theme_preference)
    return generate_theme(st.session_state.brief, st.session_state.brief.get("presentation_mode", "AI Decide"))


def scaffold_missing_brief(brief: dict[str, Any]) -> list[str]:
    """Create explicit, editable starter copy so the planning workflow never dead-ends."""
    title = str(brief.get("project_title") or "New Project Presentation").strip()
    domain = str(brief.get("project_domain") or "cross-industry innovation").strip()
    starter_fields = {
        "project_title": title,
        "audience": "Decision-makers, project stakeholders, and intended users",
        "project_domain": domain,
        "project_theme": "Clarity, evidence, and measurable outcomes",
        "theme": "Clarity, evidence, and measurable outcomes",
        "industry": "Cross-industry",
        "problem_title": f"Define the central problem or opportunity that {title} addresses, who experiences it, and why action is needed now.",
        "solution": f"{title} is the proposed direction. Refine this AI starter with the specific capabilities, user value, and differentiation that should lead the presentation.",
        "technical_approach": "Define the operating model, major components, process or methodology, required data, integrations, safeguards, and validation approach.",
        "feasibility": "Validate resources, dependencies, delivery stages, risks, mitigations, and the assumptions that still require human confirmation.",
        "impact": "Define measurable outcomes, a baseline, target indicators, evaluation timing, and the evidence needed before making quantified claims.",
    }
    scaffolded: list[str] = []
    for key, value in starter_fields.items():
        if not str(brief.get(key, "")).strip():
            brief[key] = value
            scaffolded.append(key)
    brief["theme"] = brief.get("project_theme", brief.get("theme", ""))
    return scaffolded


BRIEF_WIDGET_FIELDS = (
    "project_title", "presentation_type", "audience", "project_domain", "project_theme",
    "problem_title", "organization", "team_name", "problem_id", "industry", "solution",
    "technical_approach", "feasibility", "impact", "sources", "category", "team_id",
    "team_members", "footer", "enable_external_research",
)


def load_demo_information() -> None:
    """Fill the complete Create workspace and reset downstream artifacts safely."""
    scenario = st.session_state.get("demo_scenario_choice", next(iter(DEMO_BRIEFS)))
    demo = deepcopy(DEMO_BRIEFS[scenario])
    st.session_state.brief = demo
    for field in BRIEF_WIDGET_FIELDS:
        st.session_state[f"brief_{field}"] = demo.get(field, False if field == "enable_external_research" else "")
    count_by_type = {"Research Presentation": "15", "Startup Pitch": "12", "Strategy Deck": "15", "Product Demo": "10"}
    selected_count = count_by_type.get(demo.get("presentation_type", ""), "12")
    st.session_state.slide_count_choice = selected_count
    st.session_state.slide_count_widget = selected_count
    st.session_state.duration_choice = int(demo.get("duration_minutes", 10))
    st.session_state.density_choice = "Detailed"
    st.session_state.animation_choice = "Professional"
    st.session_state.deck_mode_choice = demo.get("presentation_mode", "AI Decide")
    st.session_state.plan = None
    st.session_state.plan_approved = False
    st.session_state.presentation = None
    st.session_state.brief_scaffolded_fields = []
    st.session_state.undo_stack = []
    st.session_state.redo_stack = []
    st.session_state.demo_information_loaded = True


def commit_presentation(updated: Presentation, label: str) -> None:
    updated = Presentation.model_validate(updated.model_dump())
    current = st.session_state.presentation
    if current:
        st.session_state.undo_stack.append(current.model_dump())
        st.session_state.undo_stack = st.session_state.undo_stack[-25:]
    st.session_state.redo_stack = []
    updated.updated_at = datetime.utcnow().isoformat() + "Z"
    st.session_state.presentation = updated
    st.session_state.selected_slide = min(st.session_state.selected_slide, max(0, len(updated.slides) - 1))
    repo.save_presentation(updated.model_dump(), st.session_state.project_id)
    repo.add_revision(updated.presentation_id, label, updated.model_dump())


def undo() -> None:
    if not st.session_state.undo_stack or not st.session_state.presentation:
        return
    st.session_state.redo_stack.append(st.session_state.presentation.model_dump())
    st.session_state.presentation = Presentation.model_validate(st.session_state.undo_stack.pop())


def redo() -> None:
    if not st.session_state.redo_stack or not st.session_state.presentation:
        return
    st.session_state.undo_stack.append(st.session_state.presentation.model_dump())
    st.session_state.presentation = Presentation.model_validate(st.session_state.redo_stack.pop())


def cycle_selected_slide_design() -> None:
    presentation = st.session_state.presentation
    if not presentation:
        return
    index = min(st.session_state.selected_slide, len(presentation.slides) - 1)
    updated = cycle_slide_layout(presentation, index)
    st.session_state[f"design_layout_{presentation.slides[index].id}"] = updated.slides[index].layout
    commit_presentation(updated, f"Cycled layout for {updated.slides[index].title}")


def select_studio_slide() -> None:
    presentation = st.session_state.presentation
    selected_id = st.session_state.get("studio_slide_navigator")
    if not presentation or not selected_id:
        return
    for index, slide in enumerate(presentation.slides):
        if slide.id == selected_id:
            st.session_state.selected_slide = index
            return


def navigate_studio_slide(direction: int) -> None:
    presentation = st.session_state.presentation
    if not presentation:
        return
    target = max(0, min(len(presentation.slides) - 1, st.session_state.selected_slide + direction))
    st.session_state.selected_slide = target
    st.session_state.studio_slide_navigator = presentation.slides[target].id


def model_router() -> ModelRouter:
    settings = st.session_state.settings
    return ModelRouter(
        ModelConfig(
            provider=settings["provider"], api_key=settings["api_key"], model=settings["model"],
            max_retries=1,
        ),
        repo,
    )


theme = current_theme()
st.markdown(theme_css(theme), unsafe_allow_html=True)
page = st.session_state.main_navigation
if page == "Home":
    st.markdown("<style>[data-testid='stSidebar']{display:none!important}[data-testid='stSidebarCollapsedControl']{display:none!important}</style>", unsafe_allow_html=True)
    st.markdown('<span id="top" class="p-home-marker"></span>', unsafe_allow_html=True)
    with st.container(border=True):
        st.markdown('<span class="p-navbar-anchor"></span>', unsafe_allow_html=True)
        nav_brand, nav_links, nav_action = st.columns([1.15, 1.25, .55], vertical_alignment="center")
        with nav_brand:
            st.markdown('<div class="p-brand"><span class="p-mark">प्र</span><div>Prastuti AI<small>Presentation Intelligence 3.0</small></div></div>', unsafe_allow_html=True)
        with nav_links:
            st.markdown('<nav class="p-nav-menu" aria-label="Landing page sections" style="display:flex;align-items:center;justify-content:center;gap:26px;min-height:40px"><a style="color:#62717b;text-decoration:none;font-size:11px;font-weight:700;white-space:nowrap" href="#top">Overview</a><a style="color:#62717b;text-decoration:none;font-size:11px;font-weight:700;white-space:nowrap" href="#features">Features</a><a style="color:#62717b;text-decoration:none;font-size:11px;font-weight:700;white-space:nowrap" href="#workflow">How it works</a><a style="color:#62717b;text-decoration:none;font-size:11px;font-weight:700;white-space:nowrap" href="#contact">Contact</a></nav>', unsafe_allow_html=True)
        with nav_action:
            st.button("Start building  →", key="nav_start_building", type="primary", use_container_width=True, on_click=navigate_to, args=("Create Project",))

if page != "Home":
    with st.sidebar:
        st.markdown('<div class="p-side-brand"><div class="p-side-orb">प्र</div><div><b>Prastuti AI</b><small>Enterprise Workspace</small></div></div>', unsafe_allow_html=True)
        st.caption("PRIMARY WORKSPACES")
        page = st.radio("Navigation", WORKSPACES, label_visibility="collapsed", key="main_navigation", on_change=sync_side_navigation)
        st.button("← Back to landing page", key="side_home", use_container_width=True, on_click=navigate_to, args=("Home",))
        st.divider()
        st.caption("PROJECT INTELLIGENCE")
        st.markdown(f"**{st.session_state.brief.get('project_title') or 'Untitled presentation'}**")
        st.caption(f"{st.session_state.brief.get('industry') or 'Any industry'} · {st.session_state.brief.get('project_theme') or 'Adaptive theme'}")
        if st.session_state.presentation:
            deck = st.session_state.presentation
            st.caption(f"{deck.actual_slide_count} slides · {deck.duration_minutes} min")
            st.progress(deck.evaluation.overall / 100 if deck.evaluation.overall else 0, text=f"Quality {deck.evaluation.overall}/100")
            st.progress(deck.evidence.citation_coverage / 100, text=f"Evidence {deck.evidence.citation_coverage}%")
        else:
            stage = "Outline approved" if st.session_state.plan_approved else "Outline ready" if st.session_state.plan else "Brief in progress"
            st.caption(stage)
            st.progress(evidence_score(st.session_state.brief) / 7, text="Project readiness")
        st.markdown('<div class="p-side-status"><span></span><div><b>System operational</b><small>Local security & persistence active</small></div></div>', unsafe_allow_html=True)
        st.divider()
        st.caption("QUICK ACCESS")
        q1, q2 = st.columns(2)
        q1.button("Create", use_container_width=True, key="side_create", on_click=navigate_to, args=("Create Project",))
        q2.button("Studio", use_container_width=True, key="side_studio", on_click=navigate_to, args=("Presentation Studio",))
        st.caption("API keys remain in session memory and are never persisted by Prastuti.")


def dashboard() -> None:
    with st.container(border=True):
        hero_left, hero_right = st.columns([1.16, 1], gap="large", vertical_alignment="center")
        with hero_left:
            st.markdown(
                """<div class="p-landing-copy"><div class="p-landing-label"><span></span>Human-guided presentation intelligence</div><h1>Your strongest ideas deserve <em>more than a template.</em></h1><p>Prastuti turns project briefs and trusted evidence into a persuasive story, an adaptive visual system, an editable PowerPoint, and a viva you are ready to defend.</p></div>""",
                unsafe_allow_html=True,
            )
            hero_cta1, hero_cta2 = st.columns([1, 1.15])
            hero_cta1.button("Build my presentation  →", key="landing_create", type="primary", use_container_width=True, on_click=navigate_to, args=("Create Project",))
            hero_cta2.button("See the intelligence layer", key="landing_intelligence", use_container_width=True, on_click=navigate_to, args=("AI Intelligence",))
            st.markdown('<div class="p-landing-note"><span>◆</span>Private local fallback <span>◆</span>Native, editable PPTX</div>', unsafe_allow_html=True)
        with hero_right:
            st.markdown(
                """<div class="p-command-card">
                <div class="p-command-head"><div><span>PRĀSTUTI / ACTIVE DECK</span><b>Adaptive project intelligence</b></div><i>Live system</i></div>
                <div class="p-deck-stage">
                    <div class="p-deck-rail"><div class="p-deck-thumb"><span></span><span></span></div><div class="p-deck-thumb active"><span></span><span></span></div><div class="p-deck-thumb"><span></span><span></span></div><div class="p-deck-thumb"><span></span><span></span></div></div>
                    <div class="p-deck-canvas"><div class="p-deck-meta">08 / OUTCOME MODEL</div><div class="p-score-ring"><strong>92</strong><small>QUALITY</small></div><h3>Show measurable value,<br><em>not vanity metrics.</em></h3><div class="p-mini-chart"><span style="--h:42%"></span><span style="--h:61%"></span><span style="--h:82%"></span><span style="--h:70%"></span></div><div class="p-source-line">Evidence linked · claim status visible</div></div>
                </div>
                <div class="p-command-grid"><div><small>Evidence</small><b>86% traceable</b></div><div><small>Design</small><b>Adaptive system</b></div><div><small>Readability</small><b>Room ready</b></div></div>
                <div class="p-command-foot"><span>Human review remains in control</span><b>12 SLIDES</b></div></div>""",
                unsafe_allow_html=True,
            )

    st.markdown('<div class="p-trust"><b>BUILT WITH PURPOSE</b><span>LANGGRAPH ORCHESTRATED</span><span>HYBRID RAG</span><span>GENERATIVE DESIGN VARIANTS</span><span>NATIVE POWERPOINT</span><span>HUMAN REVIEWED</span></div>', unsafe_allow_html=True)
    cards = [
        ("14", "Specialist agents", "A coordinated workflow, not a single prompt"),
        ("8", "Evidence formats", "Documents become traceable source material"),
        ("3–60", "Dynamic slides", "Length adapts to purpose and speaking time"),
        (".pptx", "Native output", "Keep every slide editable after export"),
    ]
    st.markdown('<div class="p-metrics">' + "".join(f'<div class="p-metric"><strong>{value}</strong><span>{label}<small>{detail}</small></span></div>' for value, label, detail in cards) + "</div>", unsafe_allow_html=True)
    st.markdown('<div id="features" class="p-section-heading"><span>01 / INTELLIGENCE LAYERS</span><div><h2>One workspace that thinks across the whole presentation.</h2><p>Strategy, evidence, design, and quality stay connected—so every decision is visible, editable, and ready for review.</p></div></div>', unsafe_allow_html=True)
    st.markdown(
        """<div class="p-feature-grid">
        <div class="p-feature"><i>01 / STRATEGY</i><b>A narrative shaped around the room—not the template.</b><p>Purpose, audience, speaking time, technical depth, and evidence determine the arc before a slide is written.</p><div class="p-feature-rail"><span>Intent</span><em>→</em><span>Structure</span><em>→</em><span>Narrative</span><em>→</em><span>Approval</span></div></div>
        <div class="p-feature"><i>02 / KNOWLEDGE</i><b>Every important claim can show its work.</b><p>Secure document ingestion, hybrid retrieval, reranking, and citations keep source support close to the story.</p><div class="p-evidence-stack"><span style="--w:92%"></span><span style="--w:74%"></span><span style="--w:86%"></span></div></div>
        <div class="p-feature"><i>03 / GENERATIVE DESIGN</i><b>A fresh professional design direction on every new plan.</b><p>AI combines the project domain with a generation-specific editorial, grid, executive, or cinematic system—while preserving accessibility.</p><div class="p-theme-swatch"><span></span><span></span><span></span></div></div>
        <div class="p-feature"><i>04 / QUALITY</i><b>Review the deck through more than one lens.</b><p>Grounding, density, readability, design consistency, timing, and viva readiness remain visible before export.</p><div class="p-quality-row"><span><strong>92</strong>STORY</span><span><strong>86</strong>EVIDENCE</span><span><strong>94</strong>DESIGN</span><span><strong>90</strong>READABILITY</span></div></div>
        </div>""",
        unsafe_allow_html=True,
    )
    st.markdown(
        """<div id="workflow" class="p-section-heading"><span>02 / THE WORKFLOW</span><div><h2>From raw material to a room-ready story.</h2><p>Four clear stages keep the process fast without hiding the decisions that matter.</p></div></div><div class="p-workflow"><div><i>01 / FRAME</i><b>Define</b><p>Set the purpose, audience, duration, industry, project theme, and the decision this presentation needs to unlock.</p></div><div><i>02 / VERIFY</i><b>Ground</b><p>Index source material, retrieve evidence, rerank context, and surface unsupported claims before they reach a slide.</p></div><div><i>03 / COMPOSE</i><b>Generate</b><p>Approve the outline, AI design variant, adaptive layouts, visuals, and restrained motion—with the human still in control.</p></div><div><i>04 / DELIVER</i><b>Present</b><p>Edit the deck, rehearse the viva, evaluate quality, and export a native PowerPoint with supported slide transitions.</p></div></div>""",
        unsafe_allow_html=True,
    )
    with st.container(border=True):
        final_left, final_right = st.columns([2.2, 1], vertical_alignment="center")
        final_left.markdown('<div id="contact" class="p-final-cta"><span>CONTACT / START A PROJECT</span><h2>Make the presentation people remember—and the one you can defend.</h2><p>For a new deck, a custom brand system, or an advanced presentation workflow, open a project and shape the brief with Prastuti.</p></div>', unsafe_allow_html=True)
        final_right.button("Open a new project  →", key="landing_final_cta", type="primary", use_container_width=True, on_click=navigate_to, args=("Create Project",))


def project_studio() -> None:
    brief = st.session_state.brief
    for field in BRIEF_WIDGET_FIELDS:
        widget_key = f"brief_{field}"
        if widget_key not in st.session_state:
            st.session_state[widget_key] = brief.get(field, False if field == "enable_external_research" else "")
    for field in st.session_state.brief_scaffolded_fields:
        widget_key = f"brief_{field}"
        if field in BRIEF_WIDGET_FIELDS and not str(st.session_state.get(widget_key, "")).strip():
            st.session_state[widget_key] = brief.get(field, "")
    generation_defaults = {
        "slide_count_widget": st.session_state.slide_count_choice,
        "duration_choice": int(brief.get("duration_minutes", 10)),
        "density_choice": "Balanced",
        "animation_choice": "Professional",
        "deck_mode_choice": brief.get("presentation_mode", "AI Decide"),
    }
    for key, value in generation_defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value
    st.markdown('<div class="p-console-title"><span>01 / PROJECT DEFINITION</span><h2>Turn any project into a presentation system.</h2><p>Give the agents context, intent, evidence, and constraints. Prastuti builds the story architecture before it creates slides.</p></div>', unsafe_allow_html=True)
    demo_copy, demo_action = st.columns([2.2, 1], vertical_alignment="center")
    demo_copy.selectbox("Demo scenario", list(DEMO_BRIEFS), key="demo_scenario_choice", help="Choose one of five complete presentation briefs.")
    demo_copy.caption("Each scenario includes narrative detail, technical or operating method, risks, targets, team roles, and source leads.")
    demo_action.button(
        "✨ Fill demo information",
        key="fill_demo_information",
        type="secondary",
        use_container_width=True,
        on_click=load_demo_information,
        help="Replaces the current brief and clears any plan or deck generated from the previous information.",
    )
    if st.session_state.get("demo_information_loaded"):
        st.success("Demo information loaded. Every field remains editable—build the plan when you are ready.")
    with st.container(border=True):
        c1, c2 = st.columns(2)
        with c1:
            st.markdown('<div class="p-form-heading"><span>01</span><div><b>Project foundation</b><small>What the work is and who it serves</small></div></div>', unsafe_allow_html=True)
            brief["project_title"] = st.text_input("Project name", placeholder="e.g. Carbon accounting platform", key="brief_project_title")
            presentation_types = ["Custom", "Startup Pitch", "Investor Update", "Business Presentation", "Strategy Deck", "Sales Proposal", "Product Demo", "Technical Presentation", "Research Presentation", "Conference Presentation", "Training Deck", "Case Study", "Portfolio", "College Seminar", "Final Year Project", "Smart India Hackathon", "AI Project Presentation", "Nonprofit / Grant"]
            brief["presentation_type"] = st.selectbox(
                "Presentation type",
                presentation_types,
                key="brief_presentation_type",
            )
            brief["audience"] = st.text_input("Audience", placeholder="Decision-makers, customers, judges, investors…", key="brief_audience")
            brief["project_domain"] = st.text_input("Project domain", placeholder="Fintech, healthcare, climate, education…", key="brief_project_domain")
            brief["project_theme"] = st.text_input("Project theme", placeholder="The central idea the story should express", help="The conceptual theme used for story and design direction, such as Sustainable Agriculture, Trustworthy AI, or Digital Health.", key="brief_project_theme")
            brief["theme"] = brief["project_theme"]
            brief["problem_title"] = st.text_area("Problem / opportunity", height=120, placeholder="Describe the real problem, its context, and why it matters now.", key="brief_problem_title")
        with c2:
            st.markdown('<div class="p-form-heading"><span>02</span><div><b>Narrative intelligence</b><small>How the solution works and proves value</small></div></div>', unsafe_allow_html=True)
            brief["organization"] = st.text_input("Organization / institution", placeholder="Optional", key="brief_organization")
            brief["team_name"] = st.text_input("Team / author", placeholder="Optional", key="brief_team_name")
            brief["problem_id"] = st.text_input("Project / brief ID", placeholder="Optional", key="brief_problem_id")
            brief["industry"] = st.text_input("Industry / sector", placeholder="Used for language and visual direction", help="Used to adapt terminology, visual tone, impact framing, and expected evidence.", key="brief_industry")
            brief["solution"] = st.text_area("Proposed solution", height=120, placeholder="Explain the value proposition, key capabilities, and why this approach is different.", key="brief_solution")
            brief["technical_approach"] = st.text_area("Method / technical approach", height=120, placeholder="Architecture, process, methodology, data, tools, or operating model.", key="brief_technical_approach")
        st.markdown('<div class="p-form-heading compact"><span>03</span><div><b>Proof and constraints</b><small>What is feasible, measurable, and supported</small></div></div>', unsafe_allow_html=True)
        c1, c2 = st.columns(2)
        with c1:
            brief["feasibility"] = st.text_area("Feasibility and risks", height=100, key="brief_feasibility")
        with c2:
            brief["impact"] = st.text_area("Impact and measurement", height=100, key="brief_impact")
        brief["sources"] = st.text_area("Source list — one citation or URL per line", height=90, key="brief_sources")
        with st.expander("Team, authorship & delivery metadata"):
            meta1, meta2 = st.columns(2)
            brief["category"] = meta1.text_input("Project category", placeholder="Software, hardware, research…", key="brief_category")
            brief["team_id"] = meta2.text_input("Team ID", placeholder="Optional", key="brief_team_id")
            brief["team_members"] = st.text_area("Team members and roles", height=90, placeholder="One role per line or separate roles with semicolons", key="brief_team_members")
            brief["footer"] = st.text_input("Presentation footer", placeholder="Team · project · confidentiality label", key="brief_footer")
        brief["enable_external_research"] = st.checkbox(
            "Enable opt-in scholarly discovery during the Research Agent run",
            help="Queries Crossref metadata. Discovered papers remain verification leads and are not automatically treated as evidence.",
            key="brief_enable_external_research",
        )

    st.markdown('<div class="p-console-title compact"><span>02 / GENERATION CONTROL</span><h2>Presentation intelligence</h2><p>Control pacing and density, or let the planning agents choose from the brief.</p></div>', unsafe_allow_html=True)
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        choice_options = ["AI Decide", "5", "6", "7", "8", "10", "12", "15", "20", "25", "30", "Custom"]
        st.session_state.slide_count_choice = st.selectbox("Slides", choice_options, key="slide_count_widget")
        if st.session_state.slide_count_choice == "Custom":
            st.session_state.custom_slide_count = st.number_input("Custom slide count", 3, 60, st.session_state.custom_slide_count)
    with c2:
        duration_choice = st.selectbox("Duration", [3, 5, 7, 10, 12, 15, 20, 30, "Custom"], key="duration_choice")
        brief["duration_minutes"] = st.number_input("Custom minutes", 1, 180, int(brief.get("duration_minutes", 10))) if duration_choice == "Custom" else int(duration_choice)
    with c3:
        density_label = st.selectbox("Content density", ["Minimal", "Balanced", "Detailed", "Academic"], key="density_choice")
    with c4:
        animation_mode = st.selectbox("Animation", ["None", "Minimal", "Professional", "Dynamic", "Technical", "Cinematic", "AI Recommended"], key="animation_choice")
        brief["presentation_mode"] = st.selectbox("Deck mode", ["AI Decide", "Light", "Dark"], key="deck_mode_choice")

    recommendation = recommend_slide_count(brief, int(brief["duration_minutes"]), brief["presentation_type"])
    if st.session_state.slide_count_choice == "AI Decide":
        requested_count = recommendation["count"]
        st.success(f"AI recommendation: **{requested_count} slides** · {recommendation['duration']}")
        st.caption(recommendation["reason"])
        override = st.number_input("Accept or override recommendation", 3, 60, requested_count)
        requested_count = int(override)
    elif st.session_state.slide_count_choice == "Custom":
        requested_count = int(st.session_state.custom_slide_count)
    else:
        requested_count = int(st.session_state.slide_count_choice)

    readiness = evidence_score(brief)
    st.progress(readiness / 7, text=f"Brief evidence readiness: {readiness}/7 areas")
    errors = validate_brief(brief)
    if errors:
        missing_items = "".join(f"<li>{escape(error)}</li>" for error in errors)
        st.markdown(f'<div class="p-readiness"><div><b>Fast-start is ready</b><small>Build now and AI will create clearly marked, editable starter copy for missing details.</small></div><ul>{missing_items}</ul></div>', unsafe_allow_html=True)
    a, b, c = st.columns([1.2, 1, 1])
    with a:
        if st.button("Build AI presentation plan  →", type="primary", use_container_width=True):
            scaffolded = scaffold_missing_brief(brief)
            remaining_errors = validate_brief(brief)
            if remaining_errors:
                st.error("The brief could not be prepared safely. Review the highlighted fields and try again.")
            else:
                st.session_state.brief_scaffolded_fields = scaffolded
                advance_design_variant(brief)
                st.session_state.plan = create_plan(brief, requested_count, int(brief["duration_minutes"]), brief["presentation_type"], density_label.lower())
                st.session_state.plan_approved = False
                repo.save_project(st.session_state.project_id, brief)
                st.rerun()
    with b:
        if st.button("Regenerate plan", use_container_width=True, disabled=st.session_state.plan is None):
            advance_design_variant(brief)
            st.session_state.plan = create_plan(brief, requested_count, int(brief["duration_minutes"]), brief["presentation_type"], density_label.lower())
            st.session_state.plan_approved = False
            st.rerun()
    with c:
        st.download_button("Download project brief", json.dumps(brief, indent=2).encode(), "prastuti_project_brief.json", "application/json", use_container_width=True)

    plan: PresentationPlan | None = st.session_state.plan
    if plan:
        st.divider()
        st.markdown("### AI-generated presentation plan")
        st.caption("Every slide has a stable internal ID. Edit, reorder, add, remove, or lock items before approval.")
        if st.session_state.brief_scaffolded_fields:
            labels = ", ".join(field.replace("_", " ") for field in st.session_state.brief_scaffolded_fields)
            st.info(f"Fast-start drafted: {labels}. Review these editable fields before final delivery; no factual evidence was invented.")
        planned_theme = plan.theme_preview or generate_theme(brief, brief.get("presentation_mode", "AI Decide"))
        plan_theme_label = escape(plan.project_theme or "Not specified")
        plan_industry_label = escape(plan.industry or "Not specified")
        plan_audience_label = escape(plan.audience)
        plan_type_label = escape(plan.presentation_type)
        planned_theme_name = escape(planned_theme.theme_name)
        planned_style = escape(planned_theme.design_variant.replace("_", " ").title())
        planned_font = escape(planned_theme.heading_font)
        st.markdown(
            f"""<div class="p-plan-brief"><div><span>PROJECT THEME</span><b>{plan_theme_label}</b></div><div><span>INDUSTRY / SECTOR</span><b>{plan_industry_label}</b></div><div><span>AUDIENCE</span><b>{plan_audience_label}</b></div><div><span>STORY FORMAT</span><b>{plan_type_label} · {len(plan.outline)} slides</b></div></div>
            <div class="p-theme-strip"><div style="background:{planned_theme.primary}"></div><div style="background:{planned_theme.secondary}"></div><div style="background:{planned_theme.accent}"></div><div style="background:{planned_theme.background}"></div><p><b>{planned_theme_name}</b><br>{planned_style} · {planned_font}</p></div>""",
            unsafe_allow_html=True,
        )
        with st.expander("Why this theme and story direction"):
            st.write(plan.recommendation_reason)
            for reason in planned_theme.rationale:
                st.write(f"- {reason}")
        for index, item in enumerate(list(plan.outline)):
            with st.expander(f"{index + 1:02d} — {item.title}", expanded=False):
                edited_outline_title = st.text_input("Title", item.title, key=f"outline_title_{item.id}")
                item.title = edited_outline_title.strip() or f"Slide {index + 1}"
                item.purpose = st.text_area("Purpose", item.purpose, key=f"outline_purpose_{item.id}", height=75)
                cc1, cc2, cc3 = st.columns(3)
                with cc1:
                    item.slide_type = st.text_input("Type", item.slide_type, key=f"outline_type_{item.id}")
                with cc2:
                    layout_index = LAYOUTS.index(item.suggested_layout) if item.suggested_layout in LAYOUTS else 1
                    item.suggested_layout = st.selectbox("Layout", LAYOUTS, index=layout_index, key=f"outline_layout_{item.id}")
                with cc3:
                    item.locked = st.checkbox("Lock", item.locked, key=f"outline_lock_{item.id}")
                x1, x2, x3 = st.columns(3)
                if x1.button("Move up", key=f"outline_up_{item.id}", disabled=index == 0):
                    plan.outline[index - 1], plan.outline[index] = plan.outline[index], plan.outline[index - 1]
                    for pos, outline_item in enumerate(plan.outline, 1): outline_item.position = pos
                    st.session_state.plan_approved = False; st.rerun()
                if x2.button("Move down", key=f"outline_down_{item.id}", disabled=index == len(plan.outline) - 1):
                    plan.outline[index + 1], plan.outline[index] = plan.outline[index], plan.outline[index + 1]
                    for pos, outline_item in enumerate(plan.outline, 1): outline_item.position = pos
                    st.session_state.plan_approved = False; st.rerun()
                if x3.button("Remove", key=f"outline_remove_{item.id}", disabled=len(plan.outline) <= 3 or item.locked):
                    plan.outline.pop(index)
                    plan.requested_slide_count = len(plan.outline)
                    for pos, outline_item in enumerate(plan.outline, 1): outline_item.position = pos
                    st.session_state.plan_approved = False; st.rerun()
        c1, c2, c3 = st.columns(3)
        if c1.button("Add slide to plan", use_container_width=True):
            plan.outline.append(OutlineItem(position=len(plan.outline) + 1, title="New Slide", purpose="Define the purpose before generation"))
            plan.requested_slide_count = len(plan.outline)
            st.session_state.plan_approved = False; st.rerun()
        if c2.button("AI improve structure", use_container_width=True):
            advance_design_variant(brief)
            st.session_state.plan = create_plan(brief, len(plan.outline), int(brief["duration_minutes"]), brief["presentation_type"], density_label.lower())
            st.session_state.plan_approved = False; st.rerun()
        if c3.button("Accept plan", type="primary", use_container_width=True):
            st.session_state.plan_approved = True
            st.success("Plan approved. Full presentation generation is now unlocked.")

        if st.session_state.plan_approved:
            if st.button("Generate complete presentation", type="primary", use_container_width=True):
                workflow = PresentationWorkflow(repo, knowledge_base, model_router())
                status_box = st.status("Running the LangGraph agent workflow…", expanded=True)
                latest = None
                event_count = 0
                try:
                    for snapshot in workflow.stream(
                        brief, st.session_state.project_id, len(plan.outline), int(brief["duration_minutes"]),
                        brief["presentation_type"], density_label.lower(), animation_mode,
                        st.session_state.settings["max_revision_iterations"], plan,
                    ):
                        latest = snapshot
                        events = snapshot.get("events", [])
                        if len(events) > event_count:
                            event = events[-1]
                            status_box.write(f"✓ {event['agent']} — {event['message']}")
                            event_count = len(events)
                    if not latest or "presentation" not in latest:
                        raise RuntimeError("The workflow ended without a validated presentation.")
                    generated = latest["presentation"]
                    if st.session_state.theme_mode in {"Manual Theme", "Hybrid Theme"} and st.session_state.theme_preference:
                        generated.theme = ThemeConfig.model_validate(st.session_state.theme_preference)
                    st.session_state.presentation = generated
                    st.session_state.workflow_events = latest.get("events", [])
                    st.session_state.workflow_warnings = latest.get("warnings", [])
                    st.session_state.workflow_changes = latest.get("revision_changes", [])
                    st.session_state.generation_source = st.session_state.settings["model"] if model_router().enabled else "Local deterministic intelligence"
                    st.session_state.undo_stack = []
                    st.session_state.redo_stack = []
                    repo.save_presentation(generated.model_dump(), st.session_state.project_id)
                    repo.add_revision(generated.presentation_id, "Initial agentic generation", generated.model_dump())
                    status_box.update(label="Presentation generated and validated", state="complete", expanded=False)
                    st.session_state.pending_navigation = "Presentation Studio"
                    st.rerun()
                except Exception as exc:
                    status_box.update(label="Generation failed safely", state="error")
                    st.error(f"Generation failed: {exc}")


def knowledge_base_page() -> None:
    st.markdown("## Knowledge Base")
    st.caption("Uploaded files are validated, parsed, chunked with overlap, embedded locally, and persisted in SQLite for hybrid retrieval.")
    uploads = st.file_uploader("Evidence documents", type=["pdf", "docx", "pptx", "txt", "md", "csv", "xlsx", "json"], accept_multiple_files=True)
    if st.button("Build / update RAG index", type="primary", disabled=not uploads):
        for upload in uploads or []:
            try:
                with st.spinner(f"Indexing {upload.name}…"):
                    result = knowledge_base.index(st.session_state.project_id, upload.name, upload.getvalue())
                st.session_state.documents.append(result)
                st.success(f"{upload.name}: {result['chunk_count']} chunks · {result['embedding']}")
                if result["prompt_injection_flags"]:
                    st.warning(f"{upload.name}: {result['prompt_injection_flags']} untrusted instruction pattern(s) isolated as document content.")
            except Exception as exc:
                st.error(f"{upload.name}: {exc}")
    if st.session_state.documents:
        st.dataframe(st.session_state.documents, use_container_width=True, hide_index=True)
    st.markdown("### Retrieval inspector")
    query = st.text_input("Search the project knowledge base", st.session_state.brief.get("project_title", ""))
    if st.button("Run hybrid search"):
        results = knowledge_base.retrieve(st.session_state.project_id, query, 8)
        if not results:
            st.info("No indexed chunks matched. Upload and index supporting documents first.")
        for result in results:
            meta = result["metadata"]
            with st.expander(f"{meta.get('source', 'Document')} · rerank {result['rerank_score']:.3f} · semantic {result['semantic_score']:.3f}"):
                st.write(result["text"])
                st.json(meta)


def ai_research_page() -> None:
    st.markdown("## AI Research")
    st.caption("Opt-in scholarly discovery through Crossref. Results are research leads, not automatically treated as factual evidence.")
    query = st.text_input("Research query", f"{st.session_state.brief.get('project_title', '')} {st.session_state.brief.get('project_domain', '')}")
    if st.button("Discover research papers", type="primary"):
        try:
            with st.spinner("Querying Crossref metadata…"):
                st.session_state.research_results = search_crossref(query)
        except Exception as exc:
            st.error(f"Research discovery failed: {exc}")
    for index, result in enumerate(st.session_state.research_results):
        with st.container(border=True):
            st.markdown(f"**{result['title']}**")
            st.caption(f"{result['authors']} · {result['year']} · {result['venue']}")
            st.write(result["url"])
            if st.button("Add as source lead", key=f"research_add_{index}"):
                line = f"{result['url']} - {result['title']} (discovery lead; verify full text before citing)"
                st.session_state.brief["sources"] = (st.session_state.brief.get("sources", "") + "\n" + line).strip()
                st.success("Added to the project source list with a verification warning.")
    st.info("Prastuti does not fabricate abstracts, statistics, or citation support from metadata-only discovery results.")


def agent_workflow_page() -> None:
    st.markdown("## Agent Workflow")
    st.caption("These rows are recorded from the actual compiled LangGraph run, including local fallback and latency metadata.")
    if not st.session_state.workflow_events:
        st.info("Generate a presentation to populate the workflow trace.")
        expected = ["Requirement Agent", "RAG Agent", "Research Agent", "Presentation Planner Agent", "Theme Agent", "Content Agent", "Layout Agent", "Visual Storytelling Agent", "Animation Planner Agent", "Evidence Agent", "Citation Agent", "Critic Agent", "Revision Agent", "Evaluation Agent"]
        for name in expected:
            st.markdown(f'<div class="p-status"><b>{name}</b><br><small>Waiting</small></div>', unsafe_allow_html=True)
        return
    st.dataframe(st.session_state.workflow_events, use_container_width=True, hide_index=True)
    if st.session_state.workflow_warnings:
        for warning in st.session_state.workflow_warnings:
            st.warning(warning)
    if st.session_state.workflow_changes:
        st.markdown("### Self-revision trace")
        for change in st.session_state.workflow_changes:
            st.write(f"- {change}")


def presentation_studio() -> None:
    st.markdown('<span class="p-studio-marker"></span><div class="p-console-title p-studio-title"><span>LIVE DECK / ADVANCED EDITOR</span><h2>Presentation Studio</h2><p>Edit on a full-width 16:9 canvas, then refine content, design, evidence, and delivery below.</p></div>', unsafe_allow_html=True)
    presentation: Presentation | None = st.session_state.presentation
    if not presentation:
        st.info("Approve an outline and generate a presentation in Project Studio first.")
        return
    layout_count = len({slide.layout for slide in presentation.slides})
    st.markdown(
        f'<div class="p-studio-meta"><span><b>{presentation.actual_slide_count}</b> slides</span><span><b>{layout_count}</b> layouts</span><span><b>{presentation.duration_minutes}</b> min</span><span>{escape(presentation.theme.theme_name)}</span><span>{escape(st.session_state.generation_source)}</span></div>',
        unsafe_allow_html=True,
    )
    top1, top2, top3, top4 = st.columns([1, 1, 1.15, 1.55])
    if top1.button("Undo", disabled=not st.session_state.undo_stack, use_container_width=True): undo(); st.rerun()
    if top2.button("Redo", disabled=not st.session_state.redo_stack, use_container_width=True): redo(); st.rerun()
    if top3.button("Save version", use_container_width=True):
        repo.add_revision(presentation.presentation_id, "Manual checkpoint", presentation.model_dump()); st.success("Version saved.")
    if top4.button("✦ Fresh design", key="fresh_design_pass", use_container_width=True, help="Advances to a new theme system and rotates every unlocked slide to a compatible layout."):
        commit_presentation(refresh_design(presentation, st.session_state.brief), "Fresh design pass")
        st.rerun()
    with st.expander("Versions & restore"):
        revisions = repo.list_revisions(presentation.presentation_id)
        if revisions:
            revision_lookup = {f"v{item['id']} · {item['label']} · {item['created_at'][:19]}": item["id"] for item in revisions}
            selected_revision = st.selectbox("Saved revision", list(revision_lookup), key="revision_restore_select")
            if st.button("Restore selected revision", key="revision_restore_button"):
                restored_data = repo.load_revision(revision_lookup[selected_revision])
                if restored_data:
                    commit_presentation(Presentation.model_validate(restored_data), f"Restored {selected_revision}")
                    st.rerun()
        else:
            st.caption("No saved revisions yet.")

    st.session_state.selected_slide = min(st.session_state.selected_slide, len(presentation.slides) - 1)
    selected = st.session_state.selected_slide
    current_id = presentation.slides[selected].id
    if st.session_state.get("studio_slide_navigator") != current_id:
        st.session_state.studio_slide_navigator = current_id
    slide_ids = [item.id for item in presentation.slides]
    slide_labels = {
        item.id: f"{index + 1:02d}  ·  {item.title}{'  ·  Locked' if item.locked else ''}{'  ·  Hidden' if item.hidden else ''}"
        for index, item in enumerate(presentation.slides)
    }
    nav1, nav2, nav3, nav4 = st.columns([0.55, 4.4, 0.55, 1.05], vertical_alignment="bottom")
    nav1.button("←", key="studio_previous", disabled=selected == 0, use_container_width=True, on_click=navigate_studio_slide, args=(-1,))
    nav2.selectbox(
        "Current slide",
        slide_ids,
        key="studio_slide_navigator",
        format_func=lambda slide_id: slide_labels[slide_id],
        on_change=select_studio_slide,
    )
    nav3.button("→", key="studio_next", disabled=selected == len(presentation.slides) - 1, use_container_width=True, on_click=navigate_studio_slide, args=(1,))
    if nav4.button("＋ Add slide", key="studio_add_slide", use_container_width=True):
        commit_presentation(add_slide(presentation, selected), "Slide added")
        st.session_state.selected_slide = selected + 1
        st.rerun()

    slide = presentation.slides[selected]
    canvas_label, canvas_toggle = st.columns([4, 1], vertical_alignment="center")
    canvas_label.markdown(f'<div class="p-canvas-label"><b>FULL-SIZE CANVAS</b><span>{escape(slide.layout.replace("_", " ").title())} · {escape(slide.evidence_status)}</span></div>', unsafe_allow_html=True)
    animate = canvas_toggle.toggle("Animate preview", value=False, help="Web preview only. PowerPoint export uses supported slide transitions.")
    st.markdown('<div class="p-canvas-anchor"></div>', unsafe_allow_html=True)
    st.markdown(slide_preview_html(slide, selected, presentation.theme, animate), unsafe_allow_html=True)
    c1, c2, c3, c4, c5 = st.columns(5)
    if c1.button("↑ Move up", disabled=selected == 0, use_container_width=True):
        updated, target = move_slide(presentation, selected, -1); commit_presentation(updated, "Slide reordered"); st.session_state.selected_slide = target; st.rerun()
    if c2.button("↓ Move down", disabled=selected == len(presentation.slides) - 1, use_container_width=True):
        updated, target = move_slide(presentation, selected, 1); commit_presentation(updated, "Slide reordered"); st.session_state.selected_slide = target; st.rerun()
    if c3.button("Duplicate", use_container_width=True):
        commit_presentation(duplicate_slide(presentation, selected), "Slide duplicated"); st.session_state.selected_slide += 1; st.rerun()
    if c4.button("Regenerate", disabled=slide.locked, use_container_width=True):
        commit_presentation(regenerate_slide(presentation, selected, st.session_state.brief), "Slide regenerated"); st.rerun()
    if c5.button("Delete", disabled=slide.locked or len(presentation.slides) <= 3, use_container_width=True):
        commit_presentation(delete_slide(presentation, selected), "Slide deleted"); st.rerun()

    st.markdown('<div class="p-inspector-heading"><span>SLIDE INSPECTOR</span><b>Refine the selected slide</b></div>', unsafe_allow_html=True)
    right = st.container()
    with right:
        tabs = st.tabs(["Content", "Design", "AI Copilot", "Evidence"])
        with tabs[0]:
            slide = presentation.slides[selected]
            content_left, content_right = st.columns([1, 1.2], gap="large")
            with content_left:
                title = st.text_input("Title", slide.title, key=f"edit_title_{slide.id}", disabled=slide.locked)
                subtitle = st.text_area("Subtitle", slide.subtitle, key=f"edit_subtitle_{slide.id}", height=92, disabled=slide.locked)
                notes = st.text_area("Speaker notes", slide.speaker_notes, key=f"edit_notes_{slide.id}", height=185, disabled=slide.locked)
            with content_right:
                content_json = st.text_area("Structured content JSON", json.dumps(slide.content, indent=2, ensure_ascii=False), key=f"edit_content_{slide.id}", height=370, disabled=slide.locked)
            if st.button("Save content", type="primary", disabled=slide.locked, use_container_width=True):
                try:
                    updated = presentation.model_copy(deep=True)
                    safe_title = title.strip() or f"Slide {updated.slides[selected].position}"
                    updated.slides[selected].title = safe_title
                    updated.slides[selected].subtitle = subtitle
                    updated.slides[selected].content = json.loads(content_json)
                    updated.slides[selected].speaker_notes = notes
                    updated = Presentation.model_validate(updated.model_dump())
                    commit_presentation(updated, f"Edited {safe_title}"); st.rerun()
                except (json.JSONDecodeError, ValidationError) as exc:
                    st.error(f"Content validation failed: {exc}")
        with tabs[1]:
            slide = presentation.slides[selected]
            layout_guidance = {
                "geo_map": ("Coverage map", "Editable schematic route with four markers and an evidence-safe map legend."),
                "image_story": ("Image story", "One project image plus a three-part situation, intervention, and proof narrative."),
                "matrix": ("Decision matrix", "Four priorities arranged for effort and evidence-confidence discussion."),
                "architecture": ("System architecture", "Editable component boundaries, flows, operating principles, and review controls."),
                "dashboard": ("Executive dashboard", "Outcome cards or an evidence-backed native chart with measurement context."),
                "research_evidence": ("Evidence board", "Sources, supported claims, evidence gaps, and questions to resolve."),
            }
            design1, design2, design3 = st.columns(3, gap="large")
            with design1:
                layout = st.selectbox(
                    "Layout", LAYOUTS,
                    index=LAYOUTS.index(slide.layout) if slide.layout in LAYOUTS else 1,
                    format_func=lambda value: value.replace("_", " ").title(),
                    key=f"design_layout_{slide.id}",
                )
                layout_name, layout_detail = layout_guidance.get(layout, (layout.replace("_", " ").title(), "A fully editable native-slide composition."))
                st.markdown(
                    f'<div class="p-layout-guide"><span>SELECTED DESIGN</span><b>{escape(layout_name)}</b><small>{escape(layout_detail)}</small></div>',
                    unsafe_allow_html=True,
                )
                st.button(
                    "✦ Next compatible layout",
                    key=f"cycle_layout_{slide.id}",
                    disabled=slide.locked,
                    use_container_width=True,
                    on_click=cycle_selected_slide_design,
                    help="Cycles only through layout families that can display this slide's structured content.",
                )
            with design2:
                animation = st.selectbox("Animation", ["none", "fade", "appear", "wipe", "sequential"], index=["none", "fade", "appear", "wipe", "sequential"].index(slide.animation.style), key=f"anim_{slide.id}")
                speed = st.selectbox("Speed", ["slow", "normal", "fast"], index=["slow", "normal", "fast"].index(slide.animation.speed), key=f"speed_{slide.id}")
            with design3:
                locked = st.checkbox("Lock slide", slide.locked, key=f"lock_{slide.id}")
                hidden = st.checkbox("Hide from export/play mode", slide.hidden, key=f"hide_{slide.id}")
                per_slide = st.checkbox("Use per-slide colors", slide.theme_override is not None, key=f"override_{slide.id}")
            override = slide.theme_override or presentation.theme
            if per_slide:
                color1, color2 = st.columns(2)
                accent = color1.color_picker("Slide accent", override.accent, key=f"accent_{slide.id}")
                background = color2.color_picker("Slide background", override.background, key=f"background_{slide.id}")
            else:
                accent, background = override.accent, override.background

            st.markdown('<div class="p-design-section"><span>VISUAL ASSET</span><b>Add a real project image</b><small>PNG or JPEG · embedded in preview, JSON, and PowerPoint · maximum 8 MB</small></div>', unsafe_allow_html=True)
            image_left, image_right = st.columns([1.2, 1], gap="large")
            with image_left:
                uploaded_image = st.file_uploader(
                    "Slide image",
                    type=["png", "jpg", "jpeg"],
                    key=f"slide_image_{slide.id}",
                    disabled=slide.locked,
                    help="Use screenshots, product photos, diagrams, or field images you are allowed to present.",
                )
            existing_image = next((visual for visual in slide.visuals if isinstance(visual, dict) and visual.get("data_base64")), None)
            with image_right:
                image_alt = st.text_input(
                    "Image caption / alt text",
                    value=str((existing_image or {}).get("alt_text") or "Project visual supporting this slide"),
                    key=f"slide_image_alt_{slide.id}",
                    disabled=slide.locked,
                )
                if existing_image:
                    st.success(f"Attached: {existing_image.get('name', 'project image')}")
            media_actions = st.columns(2)
            if media_actions[0].button("Attach image + use image story", disabled=slide.locked or uploaded_image is None, use_container_width=True, key=f"attach_slide_image_{slide.id}"):
                payload = uploaded_image.getvalue()
                mime_type = uploaded_image.type if uploaded_image.type in {"image/png", "image/jpeg"} else ""
                if not mime_type:
                    st.error("Only valid PNG and JPEG files can be attached.")
                elif len(payload) > 8 * 1024 * 1024:
                    st.error("The slide image is larger than 8 MB.")
                else:
                    updated = presentation.model_copy(deep=True)
                    target = updated.slides[selected]
                    target.visuals = [visual for visual in target.visuals if not (isinstance(visual, dict) and visual.get("data_base64"))]
                    target.visuals.append({
                        "type": "image", "name": uploaded_image.name, "mime_type": mime_type,
                        "data_base64": base64.b64encode(payload).decode("ascii"),
                        "alt_text": image_alt.strip() or "Project image", "factual": False,
                    })
                    target.layout = "image_story"
                    commit_presentation(updated, f"Attached image to {target.title}")
                    st.rerun()
            if media_actions[1].button("Remove attached image", disabled=slide.locked or existing_image is None, use_container_width=True, key=f"remove_slide_image_{slide.id}"):
                updated = presentation.model_copy(deep=True)
                updated.slides[selected].visuals = [visual for visual in updated.slides[selected].visuals if not (isinstance(visual, dict) and visual.get("data_base64"))]
                commit_presentation(updated, f"Removed image from {updated.slides[selected].title}")
                st.rerun()
            if st.button("Apply slide design", type="primary", use_container_width=True):
                updated = presentation.model_copy(deep=True)
                target = updated.slides[selected]
                target.layout = layout; target.animation.style = animation; target.animation.speed = speed
                target.locked = locked; target.hidden = hidden
                if per_slide:
                    data = (target.theme_override or updated.theme).model_dump(); data.update({"accent": accent, "background": background})
                    target.theme_override = ThemeConfig.model_validate(data)
                else:
                    target.theme_override = None
                commit_presentation(updated, f"Designed {target.title}"); st.rerun()
            st.caption("Native PPTX supports fade and wipe slide transitions. Sequential object reveal remains preview metadata.")
        with tabs[2]:
            copilot_left, copilot_right = st.columns([1.35, 1], gap="large")
            with copilot_left:
                command = st.text_area("Slide copilot command", height=150, placeholder="Make this more technical, use fewer words, or convert it into architecture.", key=f"slide_ai_{slide.id}")
                if st.button("Apply to this slide", type="primary", use_container_width=True):
                    updated, changes, proposal = apply_copilot(presentation, command, selected)
                    if changes: commit_presentation(updated, "Slide copilot edit"); st.success(" ".join(changes)); st.rerun()
                    elif proposal: st.info(proposal["reason"])
                    else: st.warning("No supported edit intent was detected.")
            with copilot_right:
                st.markdown("**Try a focused instruction**")
                st.caption("• Make this more technical\n\n• Reduce visible text\n\n• Convert this into architecture\n\n• Use a stronger comparison layout")
        with tabs[3]:
            evidence1, evidence2, evidence3 = st.columns(3)
            evidence1.metric("Quality", f"{slide.quality_score}/100")
            evidence2.metric("Evidence status", slide.evidence_status)
            evidence3.metric("Citations", len(slide.citations))
            for citation in slide.citations:
                st.caption(f"{citation.source}{f' · p.{citation.page}' if citation.page else ''}\n\n{citation.excerpt[:240]}")
            if not slide.citations:
                st.warning("No citation is mapped to this slide. Add evidence before presenting factual claims.")

    st.divider()
    st.markdown("### Export center")
    try:
        pptx = make_pptx(presentation, st.session_state.brief, brand_kit=st.session_state.brand_kit)
        filename = "".join(char if char.isalnum() or char in "-_" else "_" for char in presentation.title)[:80]
        downloads = st.columns(3)
        downloads[0].download_button("PPTX", pptx, f"{filename}.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation", use_container_width=True)
        downloads[1].download_button("Presentation JSON", presentation.model_dump_json(indent=2).encode(), f"{filename}.json", "application/json", use_container_width=True)
        downloads[2].download_button("Evidence report", presentation.evidence.model_dump_json(indent=2).encode(), "evidence_report.json", "application/json", use_container_width=True)
        downloads_more = st.columns(3)
        downloads_more[0].download_button("Evaluation", presentation.evaluation.model_dump_json(indent=2).encode(), "evaluation_report.json", "application/json", use_container_width=True)
        notes = "\n\n".join(f"Slide {slide.position}: {slide.title}\n{slide.speaker_notes}" for slide in presentation.slides)
        downloads_more[1].download_button("Speaker notes", notes.encode(), "speaker_notes.txt", "text/plain", use_container_width=True)
        downloads_more[2].download_button("Project brief", json.dumps(st.session_state.brief, indent=2).encode(), "project_brief.json", "application/json", use_container_width=True)
    except Exception as exc:
        st.error(f"Export validation failed: {exc}")


def theme_studio() -> None:
    st.markdown("## AI Theme Studio")
    st.caption("The same validated design tokens drive this application preview and the exported PowerPoint.")
    presentation = st.session_state.presentation
    base = presentation.theme if presentation else current_theme()
    c1, c2, c3 = st.columns(3)
    with c1:
        st.session_state.theme_mode = st.selectbox("Design mode", ["AI Theme", "Manual Theme", "Hybrid Theme"], index=["AI Theme", "Manual Theme", "Hybrid Theme"].index(st.session_state.theme_mode))
    with c2:
        preset_name = st.selectbox("Starting preset", ["AI Generated", *PRESETS.keys()])
    with c3:
        if st.button("Regenerate AI theme", type="primary", use_container_width=True):
            base = generate_theme(st.session_state.brief, st.session_state.brief.get("presentation_mode", "AI Decide"))
            st.session_state.theme_preference = base.model_dump()
            if presentation: commit_presentation(Presentation.model_validate({**presentation.model_dump(), "theme": base.model_dump()}), "AI theme regenerated")
            st.rerun()
    if preset_name != "AI Generated":
        base = PRESETS[preset_name].model_copy(deep=True)

    with st.form("theme_editor"):
        st.markdown("### Live design tokens")
        p1, p2, p3, p4 = st.columns(4)
        primary = p1.color_picker("Primary", base.primary)
        secondary = p2.color_picker("Secondary", base.secondary)
        accent = p3.color_picker("Accent", base.accent)
        background = p4.color_picker("Background", base.background)
        p1, p2, p3, p4 = st.columns(4)
        surface = p1.color_picker("Card / surface", base.surface)
        heading_color = p2.color_picker("Heading text", base.text_primary)
        body_color = p3.color_picker("Body / muted text", base.text_secondary)
        mode = p4.selectbox("Mode", ["light", "dark"], index=0 if base.mode == "light" else 1)
        p1, p2, p3, p4 = st.columns(4)
        heading_fonts = ["Times New Roman", "Georgia", "Aptos Display", "Aptos", "Arial", "Calibri", "Trebuchet MS"]
        body_fonts = ["Times New Roman", "Georgia", "Aptos", "Arial", "Calibri", "Trebuchet MS"]
        heading_font = p1.selectbox("Heading font", heading_fonts, index=heading_fonts.index(base.heading_font) if base.heading_font in heading_fonts else 0)
        body_font = p2.selectbox("Body font", body_fonts, index=body_fonts.index(base.body_font) if base.body_font in body_fonts else 0)
        title_size = p3.slider("Title size", 24, 48, base.title_size)
        body_size = p4.slider("Body size", 12, 24, base.body_size)
        apply_theme = st.form_submit_button("Apply theme", type="primary", use_container_width=True)
    draft = ThemeConfig(
        theme_name=base.theme_name if preset_name == "AI Generated" else preset_name,
        primary=primary, secondary=secondary, accent=accent, background=background, surface=surface,
        text_primary=heading_color, text_secondary=body_color, heading_font=heading_font,
        body_font=body_font, title_size=title_size, body_size=body_size,
        heading_size=base.heading_size, caption_size=base.caption_size, design_style=base.design_style,
        mode=mode, rationale=base.rationale,
    )
    warnings = validate_theme(draft)
    if warnings:
        for warning in warnings: st.warning(f"Contrast / readability warning: {warning}")
    else:
        st.success("All configured text/background pairs pass the built-in readability thresholds.")
    if apply_theme:
        safe = merge_theme(base, draft.model_dump())
        st.session_state.theme_preference = safe.model_dump()
        if presentation:
            updated = presentation.model_copy(deep=True); updated.theme = safe; commit_presentation(updated, "Theme applied")
        st.rerun()

    st.markdown("### Theme preview")
    preview_slide = presentation.slides[st.session_state.selected_slide] if presentation else Slide(title=st.session_state.brief.get("project_title", "Project"), subtitle="Project-aware visual identity", type="solution", layout="problem_solution", content={"left_title": "Problem", "left": [st.session_state.brief.get("problem_title", "Problem")], "right_title": "Solution", "right": [st.session_state.brief.get("solution", "Solution")]})
    st.markdown(slide_preview_html(preview_slide, 0, draft, True), unsafe_allow_html=True)
    st.markdown("### Why AI selected this theme")
    for reason in base.rationale or generate_theme(st.session_state.brief).rationale:
        st.write(f"- {reason}")

    st.markdown("### Brand Kit")
    st.caption("Brand assets retain their aspect ratio and are placed as PowerPoint picture objects, while text and diagrams remain editable.")
    brand = st.session_state.brand_kit
    bc1, bc2, bc3 = st.columns(3)
    brand["organization_name"] = bc1.text_input("Brand / organization name", brand.get("organization_name", ""), key="brand_org")
    brand["footer"] = bc2.text_input("Presentation footer", brand.get("footer", ""), key="brand_footer")
    brand["logo_position"] = bc3.selectbox("Logo position", ["Top right", "Top left", "Bottom right", "Bottom left"], index=["Top right", "Top left", "Bottom right", "Bottom left"].index(brand.get("logo_position", "Top right")))
    logo_columns = st.columns(4)
    logo_labels = [("project", "Project logo"), ("college", "College logo"), ("company", "Company logo"), ("hackathon", "Hackathon logo")]
    for column, (role, label) in zip(logo_columns, logo_labels):
        uploaded_logo = column.file_uploader(label, type=["png", "jpg", "jpeg"], key=f"brand_logo_{role}")
        if uploaded_logo:
            payload = uploaded_logo.getvalue()
            if len(payload) > 5 * 1024 * 1024:
                column.error("Logo must be under 5 MB.")
            elif not (payload.startswith(b"\x89PNG") or payload.startswith(b"\xff\xd8\xff")):
                column.error("Invalid PNG/JPEG signature.")
            else:
                brand["logos"][role] = {"name": uploaded_logo.name, "data": payload}
                column.success("Ready")
        elif role in brand.get("logos", {}):
            column.caption(f"Using {brand['logos'][role]['name']}")
    if st.button("Apply Brand Kit", use_container_width=True):
        st.session_state.brief["organization"] = brand["organization_name"] or st.session_state.brief.get("organization", "")
        st.session_state.brief["footer"] = brand["footer"]
        st.session_state.brand_kit = brand
        st.success("Brand Kit applied to preview/export settings.")

    st.markdown("### PPTX template style transfer")
    template = st.file_uploader("Reference PowerPoint", type=["pptx"], key="theme_template")
    if template:
        try:
            info = inspect_pptx(template.getvalue(), template.name)
            st.json(info)
            if st.button("Apply extracted colors", disabled=len(info["theme_colors"]) < 2):
                values = info["theme_colors"]
                overrides = {"theme_name": f"Style from {template.name}", "primary": values[0], "secondary": values[1], "accent": values[2] if len(values) > 2 else base.accent}
                transferred = merge_theme(base, overrides)
                st.session_state.theme_preference = transferred.model_dump()
                if presentation:
                    updated = presentation.model_copy(deep=True); updated.theme = transferred; commit_presentation(updated, "Template style transferred")
                st.rerun()
        except Exception as exc:
            st.error(str(exc))


def evidence_center() -> None:
    st.markdown("## Evidence Center")
    presentation = st.session_state.presentation
    if not presentation:
        st.info("Generate a presentation to inspect claim grounding."); return
    report = presentation.evidence
    cols = st.columns(4)
    cols[0].metric("Groundedness", f"{report.groundedness_score}%")
    cols[1].metric("Citation coverage", f"{report.citation_coverage}%")
    cols[2].metric("Unsupported claims", f"{report.unsupported_claim_rate}%")
    cols[3].metric("Hallucination risk", report.hallucination_risk.upper())
    for slide in presentation.slides:
        with st.expander(f"{slide.position:02d} · {slide.title} · {slide.evidence_status}"):
            if slide.citations:
                for citation in slide.citations:
                    st.markdown(f"**{citation.source}** {f'— page {citation.page}' if citation.page else ''}")
                    st.caption(citation.excerpt)
            else:
                st.warning("No direct evidence is mapped to this slide.")
    if report.missing_evidence:
        st.markdown("### Human review required")
        for gap in report.missing_evidence: st.warning(gap)


def ai_copilot_page() -> None:
    st.markdown("## Global AI Copilot")
    presentation = st.session_state.presentation
    if not presentation:
        st.info("Generate a presentation before issuing deck-level commands."); return
    st.markdown("Try: `make the complete deck minimal`, `convert to dark theme`, `use blue and purple`, `add more technical diagrams`, or `reduce to 10 slides`.")
    command = st.text_area("Deck command", height=120)
    if st.button("Interpret command", type="primary"):
        updated, changes, proposal = apply_copilot(presentation, command)
        if proposal:
            st.session_state.copilot_proposal = proposal
            st.warning(f"Human review required: change slide count to {proposal['target']}. This will rebuild the outline and preserve title-matched slides where possible.")
        if changes:
            commit_presentation(updated, "Global copilot edit")
            st.success(" ".join(changes))
            st.rerun()
        if not changes and not proposal:
            st.warning("No supported presentation-edit intent was detected.")
    proposal = st.session_state.get("copilot_proposal")
    if proposal:
        c1, c2 = st.columns(2)
        if c1.button(f"Accept {proposal['target']} slides", type="primary"):
            resized = resize_presentation(presentation, st.session_state.brief, proposal["target"])
            commit_presentation(resized, f"Resized to {proposal['target']} slides")
            st.session_state.copilot_proposal = None; st.rerun()
        if c2.button("Reject structural change"):
            st.session_state.copilot_proposal = None; st.rerun()


@st.fragment(run_every=4)
def presentation_play_mode() -> None:
    presentation: Presentation | None = st.session_state.presentation
    if not presentation:
        st.info("Generate a presentation to enter Play Mode.")
        return
    visible = [slide for slide in presentation.slides if not slide.hidden]
    if not visible:
        st.warning("All slides are hidden.")
        return
    st.session_state.play_slide = min(st.session_state.play_slide, len(visible) - 1)
    if st.session_state.play_auto:
        st.session_state.play_slide = (st.session_state.play_slide + 1) % len(visible)
    index = st.session_state.play_slide
    controls = st.columns([1, 1, 1, 1.3, 2])
    if controls[0].button("Previous", key="play_previous", use_container_width=True):
        st.session_state.play_slide = max(0, index - 1); st.rerun(scope="fragment")
    if controls[1].button("Next", key="play_next", use_container_width=True):
        st.session_state.play_slide = min(len(visible) - 1, index + 1); st.rerun(scope="fragment")
    if controls[2].button("Restart", key="play_restart", use_container_width=True):
        st.session_state.play_slide = 0; st.rerun(scope="fragment")
    if st.session_state.play_auto:
        if controls[3].button("Pause auto play", key="play_pause", use_container_width=True):
            st.session_state.play_auto = False; st.rerun(scope="fragment")
    else:
        if controls[3].button("Auto play", key="play_start_auto", use_container_width=True):
            st.session_state.play_auto = True; st.rerun(scope="fragment")
    controls[4].progress((index + 1) / len(visible), text=f"Slide {index + 1} of {len(visible)}")
    st.markdown(slide_preview_html(visible[index], index, presentation.theme, True), unsafe_allow_html=True)
    with st.expander("Presenter notes", expanded=False):
        st.write(visible[index].speaker_notes)
    st.caption("Play Mode previews planned reveals in the browser. Exported PPTX uses the supported fade/wipe slide transition assigned to each slide.")


def pitch_coach_page() -> None:
    st.markdown("## Pitch Coach & Viva Mode")
    presentation = st.session_state.presentation
    if not presentation:
        st.info("Generate a presentation to build a project-aware pitch and viva session."); return
    coach = pitch_coach(presentation, st.session_state.brief)
    tabs = st.tabs(["30-second pitch", "60-second pitch", "Presentation script", "AI Voiceover", "AI Viva"])
    with tabs[0]: st.write(coach["pitch_30_seconds"])
    with tabs[1]: st.write(coach["pitch_60_seconds"])
    with tabs[2]:
        total = sum(item["seconds"] for item in coach["script"])
        st.metric("Estimated script time", f"{total // 60}:{total % 60:02d}", delta=f"Target {presentation.duration_minutes}:00")
        if total > presentation.duration_minutes * 60: st.warning("The estimated script exceeds the selected duration.")
        st.dataframe(coach["script"], use_container_width=True, hide_index=True)
    with tabs[3]:
        st.markdown("### OpenRouter AI voiceover")
        st.caption("Generate an MP3 from the pitch or speaker script. The API key remains in this browser session and is never saved to the project database.")
        settings = st.session_state.settings
        if settings.get("provider") != "OpenRouter" or not settings.get("api_key", "").strip():
            st.warning("Select OpenRouter and enter a fresh API key in Settings before generating voiceover.")
        source_options = {
            "30-second pitch": coach["pitch_30_seconds"],
            "60-second pitch": coach["pitch_60_seconds"],
            "Full presentation script": "\n\n".join(f"Slide {row['slide']}, {row['title']}. {row['notes']}" for row in coach["script"]),
        }
        voice_source = st.selectbox("Voiceover content", list(source_options), key="tts_source")
        voice_text = st.text_area("Text to speak", source_options[voice_source], height=190, key="tts_text")
        voice_col1, voice_col2, voice_col3 = st.columns([1.45, 1, 1])
        speech_model = voice_col1.text_input(
            "OpenRouter speech model",
            "openai/gpt-4o-mini-tts-2025-12-15",
            help="Voiceover requires a speech-output model. The openai/gpt-oss-20b reasoning model cannot synthesize audio.",
        )
        speech_voice = voice_col2.text_input("Voice", "alloy")
        speech_speed = voice_col3.slider("Speed", 0.5, 2.0, 1.0, 0.05)
        can_generate_voice = settings.get("provider") == "OpenRouter" and bool(settings.get("api_key", "").strip())
        if st.button("Generate AI voiceover", type="primary", disabled=not can_generate_voice, use_container_width=True):
            try:
                with st.spinner("Generating voiceover securely through OpenRouter..."):
                    speech = generate_speech(
                        voice_text,
                        settings["api_key"],
                        speech_model,
                        voice=speech_voice,
                        response_format="mp3",
                        speed=speech_speed,
                    )
                st.session_state.tts_audio = speech.audio
                st.session_state.tts_meta = {
                    "mime_type": speech.mime_type,
                    "generation_id": speech.generation_id,
                    "model": speech.model,
                }
                st.success("Voiceover generated. The audio is held only in session memory until you download it or close the session.")
            except Exception as exc:
                st.error(f"Voiceover could not be generated: {exc}")
        if st.session_state.tts_audio:
            voice_meta = st.session_state.tts_meta or {}
            mime_type = voice_meta.get("mime_type", "audio/mpeg")
            st.audio(st.session_state.tts_audio, format=mime_type)
            st.download_button(
                "Download voiceover MP3",
                st.session_state.tts_audio,
                "prastuti_ai_voiceover.mp3",
                mime_type,
                use_container_width=True,
            )
            generation_id = voice_meta.get("generation_id")
            st.caption(f"Model: {voice_meta.get('model', 'OpenRouter speech model')}" + (f" · Generation ID: {generation_id}" if generation_id else ""))
    with tabs[4]:
        questions = coach["viva_questions"]
        if st.button("Start / restart AI Viva"):
            st.session_state.viva_index = 0; st.session_state.viva_scores = []; st.rerun()
        index = min(st.session_state.viva_index, len(questions) - 1)
        question = questions[index]
        st.markdown(f"### Question {index + 1}/{len(questions)}")
        st.write(question["question"])
        answer = st.text_area("Your answer", key=f"viva_answer_{index}", height=130)
        if st.button("Evaluate answer", type="primary"):
            expected = set(question["answer_guide"].lower().replace(",", "").replace(".", "").split())
            actual = set(answer.lower().replace(",", "").replace(".", "").split())
            coverage = len(expected & actual) / max(1, len(expected))
            score = round(35 + coverage * 65) if answer.strip() else 0
            st.session_state.viva_scores.append(score)
            st.info(f"Local rubric score: {score}/100. Answer guide: {question['answer_guide']}")
            if index < len(questions) - 1:
                st.session_state.viva_index += 1
        if st.session_state.viva_scores:
            st.metric("Viva average", f"{round(sum(st.session_state.viva_scores) / len(st.session_state.viva_scores))}/100")
        st.caption("Viva scores are a transparent keyword-coverage coaching heuristic, not a benchmark or examiner grade.")


def evaluation_lab() -> None:
    st.markdown("## Evaluation Lab")
    presentation = st.session_state.presentation
    if not presentation:
        st.info("Generate a presentation to run evaluation."); return
    if st.button("Re-run deterministic evaluation", type="primary"):
        updated = presentation.model_copy(deep=True); updated.evaluation = evaluate_presentation(updated); commit_presentation(updated, "Evaluation rerun"); st.rerun()
    report = presentation.evaluation
    st.metric("Overall presentation score", f"{report.overall}/100")
    dimensions = {
        "Content Quality": report.content_quality, "AI Depth": report.ai_depth, "Evidence": report.evidence,
        "Storytelling": report.storytelling, "Design": report.design, "Consistency": report.consistency,
        "Readability": report.readability, "Technical Depth": report.technical_depth,
    }
    st.bar_chart(dimensions, horizontal=True)
    st.caption("Scores are deterministic product diagnostics based on content structure, evidence mapping, contrast, density, and layout variation—not fabricated benchmark results.")
    st.markdown("### Actionable recommendations")
    if not report.recommendations: st.success("No critical recommendations remain.")
    for recommendation in report.recommendations: st.warning(recommendation)
    st.markdown("### Slide quality")
    st.dataframe([{"slide": slide.position, "title": slide.title, "score": slide.quality_score, "evidence": slide.evidence_status, "layout": slide.layout} for slide in presentation.slides], use_container_width=True, hide_index=True)


def settings_page() -> None:
    st.markdown("## Settings & Observability")
    settings = st.session_state.settings
    c1, c2 = st.columns(2)
    with c1:
        provider = st.selectbox("Model provider", ["Local", "OpenRouter", "OpenAI"], index=["Local", "OpenRouter", "OpenAI"].index(settings["provider"]))
        if provider == "OpenRouter":
            models = ["openai/gpt-oss-20b", "openai/gpt-4o-mini", "google/gemini-2.0-flash-001", "anthropic/claude-3.5-sonnet"]
            default_key = os.getenv("OPENROUTER_API_KEY", "")
        elif provider == "OpenAI":
            models = ["gpt-4o-mini", "gpt-4.1-mini", "gpt-4o"]
            default_key = os.getenv("OPENAI_API_KEY", "")
        else:
            models = ["deterministic-local"]
            default_key = ""
        configured_model = settings.get("model", models[0])
        model = st.selectbox("Default routed model", models, index=models.index(configured_model) if configured_model in models else 0)
        api_key = st.text_input("API key", value=settings.get("api_key") or default_key, type="password", disabled=provider == "Local")
        iterations = st.slider("Maximum self-revision iterations", 0, 3, int(settings["max_revision_iterations"]))
        if st.button("Apply runtime settings", type="primary"):
            st.session_state.settings = {"provider": provider, "api_key": api_key, "model": model, "max_revision_iterations": iterations}
            st.success("Runtime settings applied. The API key was not written to SQLite or logs.")
    with c2:
        st.markdown("### Model routing")
        st.write("Reasoning / planning → configured model\n\nDesign intelligence → configured model\n\nContent drafting → configured model\n\nRetrieval, security, export, and validation → deterministic local components")
        st.info("Every external response is Pydantic-validated. A failed call records a sanitized error and falls back to the deterministic generator.")
    st.markdown("### Local observability")
    st.json(repo.dashboard_metrics())
    st.caption(f"SQLite: {Path(repo.path).resolve()}")
    st.markdown("### Animation capability boundary")
    st.write("- Web preview: fade/reveal motion with reduced-motion support\n- PPTX export: standards-compatible fade or wipe slide transitions\n- PowerPoint object-level animation: not generated because `python-pptx` does not expose a stable public API")


def create_workspace() -> None:
    brief = st.session_state.brief
    project_name = escape(brief.get("project_title") or "Untitled presentation")
    readiness = evidence_score(brief)
    st.markdown('<span class="p-workspace-marker"></span>', unsafe_allow_html=True)
    st.markdown(
        f'<section class="p-workspace-hero"><div><span>AI PRESENTATION OPERATING SYSTEM</span><h1>{project_name}</h1><p>One adaptive workspace for startup, academic, technical, business, product, and research presentations.</p></div><div class="p-workspace-signals"><b>{readiness}/7<small>brief signal</small></b><b>4<small>design systems</small></b><b>14<small>specialist agents</small></b></div></section>',
        unsafe_allow_html=True,
    )
    tabs = st.tabs(["Brief & Story", "Evidence Library", "Research Lab"])
    with tabs[0]:
        project_studio()
    with tabs[1]:
        knowledge_base_page()
    with tabs[2]:
        ai_research_page()


def studio_workspace() -> None:
    tabs = st.tabs(["Slide Editor", "Play Mode", "Theme Studio", "AI Copilot"])
    with tabs[0]:
        presentation_studio()
    with tabs[1]:
        presentation_play_mode()
    with tabs[2]:
        theme_studio()
    with tabs[3]:
        ai_copilot_page()


def intelligence_workspace() -> None:
    tabs = st.tabs(["Agent Workflow", "Evidence", "Evaluation", "Pitch & Viva", "Settings"])
    with tabs[0]:
        agent_workflow_page()
    with tabs[1]:
        evidence_center()
    with tabs[2]:
        evaluation_lab()
    with tabs[3]:
        pitch_coach_page()
    with tabs[4]:
        settings_page()


ROUTES = {
    "Home": dashboard,
    "Create Project": create_workspace,
    "Presentation Studio": studio_workspace,
    "AI Intelligence": intelligence_workspace,
}

try:
    ROUTES[page]()
except Exception as exc:
    st.error(f"This workspace recovered from an error: {exc}")
    with st.expander("Technical details"):
        st.exception(exc)

st.markdown("<div style='height:24px'></div><div class='p-badge' style='text-align:center'>Prastuti AI 3.0 · Evidence-aware by design · Verify sources and measured results before presenting</div>", unsafe_allow_html=True)
