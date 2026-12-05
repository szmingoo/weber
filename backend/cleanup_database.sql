-- 一次性清理已下线的单元测试数据。
BEGIN;

DELETE FROM scheduled_tasks WHERE target = 'unit_test';
ALTER TABLE scheduled_tasks DROP COLUMN IF EXISTS unit_test_repo_id;

DROP TABLE IF EXISTS
    unit_test_dep_caches,
    unit_test_repairs,
    unit_test_executions,
    unit_test_files,
    unit_test_generations,
    unit_test_repo_dependencies,
    unit_test_must_list,
    unit_test_repos;

COMMIT;
