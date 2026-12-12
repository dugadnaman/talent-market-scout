# Talent Market Scout

Talent Market Scout answers a hiring request with an auditable view of job-ad activity, advertised pay, and skills. The repository includes two real runs with different clarification paths and matching JSON and Markdown exports.

## Architecture

I used a typed LangGraph workflow to separate intake, search, analysis, and reporting. Gemini turns the request into a scope and selects one approved Adzuna query through a bound tool. The graph validates the query, filters postings, and widens the date window when the search falls short of the default target of 30 relevant unique ads. It preserves the requested geography.

Gemini extracts skills from bounded posting excerpts. Python merges evidence across batches, counts ads and skills, and computes salary percentiles using comparable annualized pay. Each finding has a confidence label and posting IDs in the output. This makes it possible to check a number without asking the model to reconstruct its reasoning.

## Human-in-the-loop

An ambiguous request pauses before retrieval. LangGraph checkpoints the state and presents the questions. The API checks the session capability and current pause ID. A valid reply resumes the same thread, adds the answers to state, and runs intake again. The browser can refresh during this pause while the server session is active.

## Failure modes

Job boards cover only part of the market, and ranking influences which ads appear in the sample. Missing pay metadata can leave the annual band unavailable. Truncated descriptions can miss skills. The outlook describes observed ad activity, and candidate supply is unobserved. If a later request or batch fails, the brief preserves usable evidence and labels the result partial. Empty results produce a message without an outlook.

## With more time

I would add durable checkpoints and persistent quota controls before hosting for a wider audience. I would also compare relevance across licensed sources and verify pay metadata independently before relying on the salary figures in recruiting decisions.
