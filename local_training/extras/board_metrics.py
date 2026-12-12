"""Numeric series reported by trainers and displayed by the local training dashboard."""
# Each series keeps its source key. Only values actually present in a log are plotted.
def paired_scores(prefix: str):
    return (
        (f"{prefix}/chosen", "Chosen", "优选"), (f"{prefix}/rejected", "Rejected", "次选"),
        (f"eval_{prefix}/chosen", "Eval chosen", "验证优选"), (f"eval_{prefix}/rejected", "Eval rejected", "验证次选"),
    )


PANELS = {
    "quality": (
        ("Loss", "损失", (("loss", "Train", "训练"), ("eval_loss", "Validation", "验证"), ("predict_loss", "Test", "测试"))),
        ("Learning rate", "学习率", (("lr", "LR", "学习率"),)),
        ("Gradient norm", "梯度范数", (("grad_norm", "L2 norm", "L2 范数"),)),
        ("Validation accuracy", "验证准确率", (("eval_accuracy", "Validation", "验证"), ("predict_accuracy", "Test", "测试"))),
        ("Generation scores (0–100)", "文本生成评分（0–100）", (
            ("eval_rouge-1", "ROUGE-1", "ROUGE-1"), ("eval_rouge-2", "ROUGE-2", "ROUGE-2"),
            ("eval_rouge-l", "ROUGE-L", "ROUGE-L"), ("eval_bleu-4", "BLEU-4", "BLEU-4"),
        )),
    ),
    "preference": (
        ("Preference accuracy", "偏好准确率", (
            ("accuracy", "Train", "训练"), ("eval_rewards/accuracies", "Validation", "验证"),
        )),
        ("Reward margin", "偏好奖励差", (
            ("rewards/margins", "Train", "训练"), ("eval_rewards/margins", "Validation", "验证"),
        )),
        ("Pair rewards", "成对奖励", paired_scores("rewards")),
        ("Pair log probabilities", "成对对数概率", paired_scores("logps")),
        ("RM validation scores", "奖励模型验证评分", (
            ("eval_rm_chosen_score", "Chosen", "优选"), ("eval_rm_rejected_score", "Rejected", "次选"),
        )),
        ("RM validation margin", "奖励模型验证分差", (("eval_rm_score_margin", "Margin", "优选减次选"),)),
        ("Pair logits", "成对原始分数（logit）", paired_scores("logits")),
        ("PPO reward", "PPO 平均奖励", (
            ("reward","Rollout score","采样奖励"), ("ppo/mean_non_score_reward","Non-score","非评分奖励"),
        )),
        ("PPO score spread", "PPO 评分标准差", (("ppo/std_scores","Score SD","评分标准差"),)),
    ),
    "policy": (
        ("Policy and value losses", "策略与价值损失", (
            ("ppo/loss/policy","Policy","策略"),("ppo/loss/value","Value","价值"),
        )),
        ("Policy entropy (nat/token)", "策略熵（nat/token）", (("ppo/policy/entropy","Entropy","熵"),)),
        ("Reference KL (nat/sequence)", "参考策略 KL（nat/序列）", (("objective/kl","KL","KL"),)),
        ("Update KL (nat/token)", "更新前后 KL（nat/token）", (
            ("ppo/policy/approxkl","Approximate","近似"),("ppo/policy/policykl","Sample estimate","样本估计"),
        )),
        ("KL penalty coefficient", "KL 惩罚系数", (("objective/kl_coef","Coefficient","系数"),)),
        ("Clip fraction", "裁剪比例", (("ppo/policy/clipfrac","Policy","策略"),("ppo/val/clipfrac","Value","价值"))),
        ("Explained variance", "价值函数解释方差", (("ppo/val/var_explained","Explained variance","解释方差"),)),
        ("Returns and values", "回报与价值", (("ppo/returns/mean","Return","回报"),("ppo/val/mean","Value","价值"))),
    ),
    "performance": (
        ("Epoch", "训练轮次", (("epoch","Epoch","轮次"),)),
        ("Optimizer steps / s", "优化步数 / 秒", (("steps_per_second","Interval","区间"),)),
        ("Tokens / s", "词元数 / 秒", (("input_tokens_per_second","Input interval","区间输入"),("throughput","Input average","累计平均输入"),
            ("rollout_tokens_per_second","Rollout interval","区间 PPO 采样"),)),
        ("Tokens seen", "累计词元数", (("total_tokens","Input","输入"),("rollout_tokens_total","Rollout","PPO 采样"),)),
        ("Elapsed time (s)", "已用时间（秒）", (("elapsed_seconds","Elapsed","已用"),)),
        ("GPU memory (GiB)", "GPU 显存（GiB）", (
            ("gpu_allocated_gib","Allocated","已分配"),("gpu_reserved_gib","Reserved","已保留"),
            ("gpu_peak_allocated_gib","Peak allocated","分配峰值"),("gpu_peak_reserved_gib","Peak reserved","保留峰值"),
        )),
        ("Rollout length (tokens)", "采样序列长度（词元）", (
            ("tokens/queries_len_mean","Prompt","输入"),("tokens/responses_len_mean","Response","回答"),
        )),
        ("Eval samples / s", "验证样本数 / 秒", (("eval_samples_per_second","Evaluation","验证"),)),
    ),
}
# A bounded overview. Additional series are accessible in their corresponding detail group.
OVERVIEW_ORDER = ("Loss", "Learning rate", "Preference accuracy", "Validation accuracy", "PPO reward",
                  "Policy and value losses", "Reward margin", "Gradient norm", "Optimizer steps / s", "GPU memory (GiB)")

METRIC_KEYS = frozenset(key for panels in PANELS.values() for _, _, curves in panels for key, _, _ in curves)
PPO_STEP_KEYS = tuple(key for key in sorted(METRIC_KEYS) if key.startswith(("ppo/", "objective/", "tokens/")))
