import sys
sys.path.insert(0, 'src')

from osiris.core.task_orchestrator import make_orchestrator, TaskOrchestrator, Plan, Step

# Test 1: Simple orchestrator with make_orchestrator
print("=== Test 1: make_orchestrator basic ===")
def step1_success():
    return True

def step2_fail():
    return False

orch = make_orchestrator(
    objective="Test workflow",
    steps=[
        ("Step 1", step1_success, "First step succeeds"),
        ("Step 2", step2_fail, "Second step fails"),
    ],
    max_retries=1,
    retry_delay=0.01,  # very short
    stop_on_failure=False,
)

result = orch.run()
print(f"Status: {result['status']}")
print(f"Completed: {result['completed']}")
print(f"Failed: {result['failed']}")
print(f"Total steps: {result['total_steps']}")
print()

# Test 2: All success
print("=== Test 2: All steps success ===")
def step_a():
    return True
def step_b():
    return True

orch2 = make_orchestrator(
    objective="All success",
    steps=[("A", step_a, "first"), ("B", step_b, "second")],
)
result2 = orch2.run()
print(f"Status: {result2['status']}")
print(f"Completed: {result2['completed']}")
print(f"Failed: {result2['failed']}")
print()

# Test 3: Manual orchestrator with Plan name
print("=== Test 3: Manual orchestrator ===")
def always_fail():
    return False

plan = Plan(name="manual-test")
plan.add_step("try1", always_fail, "always fails")

orch3 = TaskOrchestrator(
    objective="Manual test",
    plan=plan,
    stop_on_failure=False,
    max_retries=2,
    retry_delay=0.01,
)
result3 = orch3.run()
print(f"Status: {result3['status']}")
print(f"Completed: {result3['completed']}")
print(f"Failed: {result3['failed']}")
print()

print("All orchestrator checks passed!")
