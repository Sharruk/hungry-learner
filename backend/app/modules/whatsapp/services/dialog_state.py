"""
Dialog states and interactive action ID prefixes for the Hungry Learner WhatsApp Bot.
"""

from enum import Enum


class BotState(str, Enum):
    INITIAL = "INITIAL"
    AWAITING_CLASS = "AWAITING_CLASS"
    AWAITING_RESOURCE_TYPE = "AWAITING_RESOURCE_TYPE"
    AWAITING_SUBJECT = "AWAITING_SUBJECT"
    AWAITING_EXAM_OR_CATEGORY = "AWAITING_EXAM_OR_CATEGORY"
    AWAITING_ITEM_SELECTION = "AWAITING_ITEM_SELECTION"
    AWAITING_MATERIAL_FILE = "AWAITING_MATERIAL_FILE"


# Interactive action ID prefixes
PREFIX_CLASS = "class_"
PREFIX_RESOURCE = "res_"
PREFIX_SUBJECT = "subj_"
PREFIX_EXAM = "exam_"
PREFIX_CATEGORY = "cat_"
PREFIX_PAPER = "paper_"
PREFIX_MATERIAL = "mat_"
PREFIX_FILE = "file_"
PREFIX_PAGE = "page_"

# Pagination scopes
PAGE_SCOPE_SUBJECT = "subj"
PAGE_SCOPE_EXAM = "exam"
PAGE_SCOPE_CATEGORY = "cat"
PAGE_SCOPE_PAPER = "paper"
PAGE_SCOPE_MATERIAL = "mat"
PAGE_SCOPE_FILE = "file"

# Common controls
ACTION_RESTART = "action_restart"
ACTION_MAIN_MENU = "action_main_menu"
ACTION_BACK = "action_back"

# Resource types
RESOURCE_QUESTION_PAPER = "question"
RESOURCE_ANSWER_KEY = "answer_key"
RESOURCE_STUDY_MATERIAL = "study_material"
