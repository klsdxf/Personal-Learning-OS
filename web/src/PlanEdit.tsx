type Task = {
  id: string;
  title: string;
  required?: boolean;
  depends_on: string[];
  rubric: { level: string };
};
type Props = {
  tasks: Task[];
  objective: string;
  deadline?: string;
  busy: boolean;
  submit: (data: Record<string, unknown>) => void;
};

export function PlanEdit({ tasks, objective, deadline, busy, submit }: Props) {
  return (
    <details>
      <summary>提议调整路线</summary>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          const values = new FormData(event.currentTarget);
          const edits = Object.fromEntries(
            tasks.map((task) => [
              task.id,
              {
                level: values.get(task.id + "-level"),
                required: values.has(task.id + "-required"),
                depends_on: values.getAll(task.id + "-depends"),
              },
            ]),
          );
          submit({
            objective: values.get("objective"),
            deadline: values.get("deadline"),
            tasks: edits,
          });
        }}
      >
        <label>
          学习目标
          <input name="objective" required defaultValue={objective} />
        </label>
        <label>
          关键期限
          <input type="date" name="deadline" defaultValue={deadline || ""} />
        </label>
        {tasks.map((t) => (
          <fieldset key={t.id}>
            <legend>{t.title}</legend>
            <label>
              验收层级
              <select name={t.id + "-level"} defaultValue={t.rubric.level}>
                {["L1", "L2", "L3", "L4"].map((l) => (
                  <option key={l}>{l}</option>
                ))}
              </select>
            </label>
            <label>
              <input
                type="checkbox"
                name={t.id + "-required"}
                defaultChecked={t.required !== false}
              />
              必修
            </label>
            {tasks
              .filter((x) => x.id !== t.id)
              .map((x) => (
                <label key={x.id}>
                  <input
                    type="checkbox"
                    name={t.id + "-depends"}
                    value={x.id}
                    defaultChecked={t.depends_on.includes(x.id)}
                  />
                  先修「{x.title}」
                </label>
              ))}
          </fieldset>
        ))}
        <button disabled={busy}>预览变更</button>
      </form>
    </details>
  );
}
