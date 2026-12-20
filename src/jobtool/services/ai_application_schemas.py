"""Versioned closed JSON response shapes, transcribed from the bundled P01-P08 prompts.

Empty example arrays are interpreted as lists of non-empty strings.
Null fields mean nullable text except explicitly typed metadata.
These contracts do not depend on mutable local prompt files at runtime.
"""
import json

_SHAPES = json.loads(r'''
{
  "P01": {
    "metadata": {
      "analysis_version": "1.0",
      "employer_identified": null,
      "employer_research_completed": null,
      "employer_research_status": null
    },
    "role_overview": {
      "job_title": null,
      "employer": null,
      "department_or_team": null,
      "location": null,
      "reporting_line": null,
      "seniority_or_level": null,
      "role_purpose": null
    },
    "responsibilities": [
      {
        "theme": null,
        "description": null,
        "importance": "high | medium | low",
        "source_basis": "explicit | inferred",
        "reason_for_priority": null
      }
    ],
    "requirements": {
      "essential": [
        {
          "requirement": null,
          "category": null,
          "priority": "high | medium | low",
          "reason_for_priority": null,
          "exact_or_close_wording": null
        }
      ],
      "desirable": [
        {
          "requirement": null,
          "category": null,
          "priority": "high | medium | low",
          "reason_for_priority": null,
          "exact_or_close_wording": null
        }
      ],
      "classification_uncertainties": []
    },
    "skills_and_competencies": {
      "technical_and_professional": [
        {
          "skill": null,
          "context": null,
          "priority": "high | medium | low"
        }
      ],
      "interpersonal_and_personal": [
        {
          "competency": null,
          "context": null,
          "priority": "high | medium | low"
        }
      ]
    },
    "experience_and_seniority": {
      "experience_requirements": [],
      "expected_autonomy": null,
      "scope_and_complexity": null,
      "role_characterisation": null,
      "interpretation_notes": []
    },
    "employer_priorities": [
      {
        "priority": "high | medium | low",
        "requirement_or_theme": null,
        "reason": null,
        "evidence_in_job_description": null
      }
    ],
    "keywords_and_terminology": {
      "role_specific": [],
      "technical_and_professional": [],
      "skills_and_competencies": [],
      "other_important_terms": []
    },
    "implicit_expectations": [
      {
        "expectation": null,
        "supporting_reasoning": null,
        "supporting_job_description_detail": null
      }
    ],
    "ambiguities_and_missing_information": [
      {
        "issue": null,
        "why_it_matters": null
      }
    ],
    "employer_research": {
      "research_status": "completed | insufficient_information | employer_not_identified | research_unavailable",
      "concise_company_summary": null,
      "relevant_company_facts": [
        {
          "fact": null,
          "relevance_to_role_or_applicant_interest": null
        }
      ],
      "possible_cover_letter_motivation_angles": [
        {
          "angle": null,
          "supporting_company_fact": null,
          "why_it_could_be_relevant": null,
          "personal_motivation_verified": false
        }
      ],
      "recommended_angle": null,
      "limitations": []
    }
  },
  "P02": {
    "metadata": {
      "profile_version": "1.0",
      "source_documents": [
        {
          "source_id": "SOURCE_ID",
          "source_type": "master_cv | historical_cover_letter | transferable_skills | other",
          "description": null
        }
      ],
      "last_updated": null
    },
    "core_profile": {
      "professional_summary": {
        "content": null,
        "source_ids": []
      },
      "employment_history": [
        {
          "employer": null,
          "job_title": null,
          "dates": null,
          "responsibilities": [
            {
              "content": null,
              "source_ids": [],
              "supporting_extract": null
            }
          ],
          "achievements": [
            {
              "content": null,
              "source_ids": [],
              "supporting_extract": null
            }
          ]
        }
      ],
      "education": [
        {
          "institution": null,
          "qualification_or_course": null,
          "dates": null,
          "details": null,
          "source_ids": [],
          "supporting_extract": null
        }
      ],
      "qualifications": [
        {
          "name": null,
          "awarding_body": null,
          "date_or_status": null,
          "source_ids": [],
          "supporting_extract": null
        }
      ],
      "technical_skills": [
        {
          "skill_or_tool": null,
          "level_or_context": null,
          "source_ids": [],
          "supporting_extract": null
        }
      ],
      "languages": [
        {
          "language": null,
          "level": null,
          "source_ids": [],
          "supporting_extract": null
        }
      ],
      "other_professional_information": [
        {
          "content": null,
          "source_ids": [],
          "supporting_extract": null
        }
      ]
    },
    "evidence_library": {
      "transferable_skills": [
        {
          "skill": null,
          "description": null,
          "evidence_examples": [
            {
              "context": null,
              "action": null,
              "outcome": null,
              "capability_demonstrated": null,
              "source_ids": [],
              "supporting_extract": null
            }
          ]
        }
      ],
      "projects": [
        {
          "name_or_description": null,
          "context": null,
          "candidate_contribution": null,
          "outcome": null,
          "source_ids": [],
          "supporting_extract": null
        }
      ],
      "achievements": [
        {
          "description": null,
          "context": null,
          "outcome": null,
          "source_ids": [],
          "supporting_extract": null
        }
      ],
      "additional_experience": [
        {
          "description": null,
          "context": null,
          "source_ids": [],
          "supporting_extract": null
        }
      ],
      "professional_interests": [
        {
          "interest": null,
          "context": null,
          "source_ids": [],
          "supporting_extract": null
        }
      ],
      "career_motivations": [
        {
          "motivation": null,
          "context": null,
          "source_ids": [],
          "supporting_extract": null
        }
      ]
    },
    "evidence_assessment": {
      "additional_information_not_in_cv": [],
      "overlapping_evidence": [],
      "contradictions": [],
      "ambiguities": [],
      "information_gaps": []
    }
  },
  "P03": {
    "metadata": {
      "strategy_version": "1.0",
      "job_title": null,
      "employer": null,
      "inputs_used": [],
      "application_specific_instructions_used": []
    },
    "overall_positioning": {
      "central_application_message": null,
      "candidate_alignment_summary": null,
      "strongest_differentiators": [],
      "main_risks_or_limitations": []
    },
    "requirement_alignment": [
      {
        "job_requirement": null,
        "importance_to_employer": "high | medium | low",
        "alignment": "direct | transferable | partial | unsupported | unclear",
        "candidate_evidence": [],
        "evidence_source_ids": [],
        "assessment_and_limitations": null
      }
    ],
    "priority_candidate_evidence": [
      {
        "evidence_or_example": null,
        "what_it_demonstrates": null,
        "relevant_job_requirement": null,
        "strength_of_evidence": "strong | moderate | limited",
        "source_ids": [],
        "recommended_use": "cv | cover_letter | both | background_only",
        "reason_for_selection": null
      }
    ],
    "cv_strategy": {
      "overall_approach": null,
      "personal_statement": {
        "recommendation": "revise | minor_adjustment | retain_unchanged",
        "reason": null,
        "relevant_candidate_evidence": [],
        "suggested_emphasis": []
      },
      "other_sections": [
        {
          "section": null,
          "current_content_or_topic": null,
          "recommendation": "consider_change | retain_unchanged",
          "reason_for_change_or_retention": null,
          "supporting_candidate_evidence": [],
          "expected_benefit": null
        }
      ],
      "changes_to_avoid": [],
      "overall_change_threshold": null
    },
    "cover_letter_strategy": {
      "central_message": null,
      "main_arguments": [
        {
          "argument": null,
          "job_requirement_or_employer_priority": null,
          "supporting_candidate_evidence": [],
          "source_ids": [],
          "why_it_is_persuasive": null,
          "limitations_or_cautions": []
        }
      ],
      "recommended_examples": [
        {
          "example": null,
          "what_it_demonstrates": null,
          "where_or_how_to_use_it": null,
          "source_ids": []
        }
      ],
      "company_motivation": {
        "recommended": false,
        "company_fact_or_theme": null,
        "candidate_connection": null,
        "personal_motivation_verified": false,
        "recommended_angle": null,
        "cautions": []
      },
      "suggested_structure": [
        {
          "section_purpose": null,
          "key_message": null,
          "evidence_or_content_to_include": [],
          "priority": "high | medium | low"
        }
      ],
      "writing_style_guidance": [],
      "content_to_avoid": []
    },
    "gaps_and_clarifications": {
      "genuine_gaps": [],
      "transferable_opportunities": [],
      "uncertain_or_conflicting_evidence": [],
      "candidate_questions": []
    },
    "cross_document_consistency": {
      "key_points_to_reinforce": [],
      "claims_that_must_remain_consistent": [],
      "unnecessary_repetition_to_avoid": [],
      "potential_inconsistencies_to_check": []
    },
    "overall_recommendation": {
      "cv_strategy_summary": null,
      "cover_letter_strategy_summary": null,
      "most_important_application_priority": null
    }
  },
  "P05": {
    "metadata": {
      "profile_version": "1.0",
      "letters_analysed": [],
      "number_of_letters_analysed": null,
      "last_updated": null
    },
    "writing_profile": {
      "overall_style": {
        "tone": null,
        "formality": null,
        "general_characteristics": [
          {
            "observation": null,
            "frequency": "consistent | variable | occasional",
            "source_ids": [],
            "illustrative_excerpt": null
          }
        ]
      },
      "language": {
        "vocabulary": [],
        "sentence_complexity": null,
        "sentence_length": null,
        "sentence_rhythm": null,
        "first_person_usage": null,
        "active_passive_voice": null,
        "recurring_expressions": [
          {
            "expression_or_pattern": null,
            "frequency": "consistent | variable | occasional",
            "source_ids": [],
            "illustrative_excerpt": null
          }
        ]
      },
      "structure": {
        "paragraph_organisation": null,
        "introduction_patterns": [
          {
            "observation": null,
            "frequency": "consistent | variable | occasional",
            "source_ids": [],
            "illustrative_excerpt": null
          }
        ],
        "development_and_flow": null,
        "conclusion_patterns": [
          {
            "observation": null,
            "frequency": "consistent | variable | occasional",
            "source_ids": [],
            "illustrative_excerpt": null
          }
        ],
        "contextual_structural_variations": []
      },
      "communication_patterns": {
        "presenting_motivation": null,
        "presenting_experience": null,
        "presenting_achievements": null,
        "presenting_strengths": null,
        "connecting_experience_to_opportunity": null
      },
      "distinctive_characteristics": [
        {
          "characteristic": null,
          "why_it_is_distinctive": null,
          "frequency": "consistent | variable | occasional",
          "source_ids": [],
          "illustrative_excerpt": null
        }
      ],
      "patterns_to_preserve": [
        {
          "guidance": null,
          "importance": "high | medium | low",
          "frequency": "consistent | variable | occasional",
          "source_ids": []
        }
      ],
      "contextual_variations": [
        {
          "context_or_condition": null,
          "observed_style_variation": null,
          "source_ids": []
        }
      ],
      "confidence_and_frequency": {
        "consistent_patterns": [],
        "variable_patterns": [],
        "occasional_patterns": [],
        "limitations": []
      }
    }
  },
  "P06": {
    "metadata": {
      "profile_version": "1.0",
      "source_material_available": true,
      "updated_from_previous_profile": false
    },
    "general_preferences": [],
    "writing_preferences": {
      "preferred_tone": [],
      "preferred_language": [],
      "sentence_and_paragraph_preferences": [],
      "preferred_structure": []
    },
    "phrases_and_approaches_to_avoid": [
      {
        "example_or_pattern": null,
        "reason": null,
        "scope": "general | context_specific"
      }
    ],
    "accuracy_and_evidence_rules": [],
    "candidate_positioning_preferences": [],
    "context_specific_guidance": [],
    "explicit_current_instructions": [],
    "conflicts_or_uncertainties": [],
    "high_priority_rules_for_future_applications": []
  },
  "P08": {
    "metadata": {
      "critic_version": "1.0",
      "job_title": null,
      "employer": null
    },
    "overall_assessment": null,
    "critical_issues": [],
    "findings": [
      {
        "severity": "critical | major | moderate | minor",
        "category": null,
        "document": "CV | cover_letter | both",
        "draft_excerpt": null,
        "problem": null,
        "why_it_matters": null,
        "recommended_correction": null,
        "evidence_or_source": []
      }
    ],
    "unsupported_or_risky_claims": [],
    "generic_or_unconvincing_language": [],
    "repetition_and_structure": [],
    "style_and_authenticity": [],
    "cv_assessment": {
      "overall_assessment": null,
      "findings": [],
      "changes_to_reconsider": [],
      "strong_elements_to_preserve": []
    },
    "cross_document_consistency": [],
    "latex_and_template_checks": [],
    "strong_elements_to_preserve": [],
    "revision_priorities": [],
    "questions_for_candidate": []
  }
}
'''
)
