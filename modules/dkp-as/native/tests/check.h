// tests/check.h — real CHECK macro (active in Debug AND Release; AS-QA-003-14).
// assert() is disabled by NDEBUG in Release builds; CHECK always runs.
#pragma once
#include <cstdio>
#include <cstdlib>
#define CHECK(cond) do { if(!(cond)){ fprintf(stderr, "CHECK FAILED %s:%d: %s\n", __FILE__, __LINE__, #cond); return 1; } } while(0)
#define CHECK_MSG(cond, msg) do { if(!(cond)){ fprintf(stderr, "CHECK FAILED %s:%d: %s (%s)\n", __FILE__, __LINE__, #cond, msg); return 1; } } while(0)
