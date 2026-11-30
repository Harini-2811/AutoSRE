# AutoSRE — AI-Powered On-Call Engineer

**AutoSRE** is an AI-powered application reliability and recovery system designed to detect application failures, investigate their causes, recommend recovery actions, and validate proposed fixes through an isolated testing environment.

## Project Overview

AutoSRE aims to automate the application incident response lifecycle while keeping human engineers in control of critical recovery decisions.

## Core Components

- **Monitoring Engine:** Detects application failures and collects logs, metrics, and health information.
- **AI Investigation Engine:** Analyzes incident evidence and recommends recovery actions.
- **Recovery Engine:** Validates proposed actions, manages isolated testing environments, and executes approved recovery procedures.
- **Target Application:** Campus Placement Management System (Campus PMS), used as the application under monitoring and recovery.

## Architecture

The project is organized as a monorepo:

```text
AutoSRE/
├── target-app/
├── monitoring/
├── ai_engine/
├── recovery/
├── infrastructure/
├── shared/
├── tests/
└── docs/
```

## Safety Approach

- Human approval before recovery testing and production execution.
- Predefined and validated recovery capabilities.
- Isolated application testing environments.
- Independent verification after recovery.
- No unrestricted execution of AI-generated commands.

## Technology Stack

*To be finalized as implementation progresses.*

## Project Status

Under active development as a hackathon project.

## Team

Developed by a team of four student developers.