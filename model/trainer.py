"""
模型训练与评估模块
================================
训练认知诊断模型，评估诊断准确率

训练流程：
1. 加载答题数据
2. 构建训练集/测试集
3. 训练模型
4. 评估指标：AUC, Accuracy, RMSE, 诊断匹配度
5. 保存模型
"""

import torch
import torch.nn as nn
import torch.nn.functional as F
import torch.optim as optim
from torch.utils.data import Dataset, DataLoader
import numpy as np
from typing import Optional, Tuple, Dict, List, Callable
import os
import json
from datetime import datetime

import sys
sys.path.append('..')
from model.diagnosis_model import CognitiveDiagnosisModel
from knowledge_graph.kg_builder import KnowledgeGraph
from data.data_processor import DataProcessor
from utils.metrics import compute_auc, compute_accuracy, compute_rmse


class AnswerDataset(Dataset):
    """答题数据集"""

    def __init__(self, student_ids, kp_ids, kp_masks, labels, question_ids=None,
                 kp_targets=None, kp_target_masks=None):
        self.student_ids = torch.LongTensor(student_ids)
        self.kp_ids = torch.LongTensor(kp_ids)
        self.kp_masks = torch.FloatTensor(kp_masks)
        self.labels = torch.FloatTensor(labels)
        self.question_ids = torch.LongTensor(question_ids) if question_ids is not None else None
        self.kp_targets = torch.FloatTensor(kp_targets) if kp_targets is not None else None
        self.kp_target_masks = torch.FloatTensor(kp_target_masks) if kp_target_masks is not None else None

    def __len__(self):
        return len(self.labels)

    def __getitem__(self, idx):
        item = {
            'student_ids': self.student_ids[idx],
            'kp_ids': self.kp_ids[idx],
            'kp_masks': self.kp_masks[idx],
            'labels': self.labels[idx]
        }
        if self.question_ids is not None:
            item['question_ids'] = self.question_ids[idx]
        if self.kp_targets is not None:
            item['kp_targets'] = self.kp_targets[idx]
            item['kp_target_masks'] = self.kp_target_masks[idx]
        return item


class ModelTrainer:
    """模型训练器"""

    def __init__(self,
                 model: CognitiveDiagnosisModel,
                 device: str = 'cpu',
                 lr: float = 0.001,
                 weight_decay: float = 1e-4):
        self.model = model.to(device)
        self.device = device
        self.optimizer = optim.Adam(model.parameters(), lr=lr, weight_decay=weight_decay)
        self.criterion = nn.BCELoss()
        self.history = {'train_loss': [], 'train_answer_loss': [], 'train_kp_loss': [], 'val_loss': [], 'val_auc': [], 'val_acc': []}

    def train(self,
              train_data: Tuple,
              val_data: Tuple,
              epochs: int = 100,
              batch_size: int = 64,
              save_path: Optional[str] = None,
              patience: int = 15,
              on_epoch: Optional[Callable[[Dict], None]] = None):
        """训练模型（带early stopping）

        on_epoch: 可选回调，每完成一个 epoch 调用一次，传入
            {"epoch", "epochs", "train_loss", "val_loss", "val_auc", "val_acc"}
            供外部（如后台任务）汇报训练进度。
        """

        train_dataset = AnswerDataset(*train_data)
        val_dataset = AnswerDataset(*val_data)

        train_loader = DataLoader(train_dataset, batch_size=batch_size, shuffle=True)
        val_loader = DataLoader(val_dataset, batch_size=batch_size, shuffle=False)

        if not len(train_dataset) or not len(val_dataset):
            raise ValueError("训练集和验证集不能为空")
        best_val_auc = -1.0
        best_selection = float('-inf')
        self.validation_auc_defined = len(np.unique(val_data[3])) == 2
        self.selection_metric = 'validation_auc' if self.validation_auc_defined else 'validation_answer_bce'
        best_epoch = 0
        no_improve_count = 0

        # 学习率调度器（验证集不再提升时降低学习率）
        scheduler = optim.lr_scheduler.ReduceLROnPlateau(
            self.optimizer, mode='max', factor=0.5, patience=6, min_lr=1e-5
        )

        for epoch in range(1, epochs + 1):
            # 训练阶段
            self.model.train()
            total_loss, total_answer_loss, total_kp_loss = 0, 0, 0
            num_batches = 0

            for batch in train_loader:
                student_ids = batch['student_ids'].to(self.device)
                kp_ids = batch['kp_ids'].to(self.device)
                kp_masks = batch['kp_masks'].to(self.device)
                labels = batch['labels'].to(self.device)

                self.optimizer.zero_grad()
                question_ids = batch.get('question_ids')
                pred_q = self.model.predict_question(student_ids, kp_ids, kp_masks,
                            question_ids.to(self.device) if question_ids is not None else None)
                answer_loss = self.criterion(pred_q, labels)
                loss = answer_loss
                auxiliary_loss = pred_q.new_tensor(0.)
                if 'kp_targets' in batch:
                    target_mask = batch['kp_target_masks'].to(self.device)
                    if target_mask.sum() > 0:
                        mastery = self.model(student_ids, kp_ids, kp_masks)
                        dim_loss = F.binary_cross_entropy(mastery.clamp(1e-6, 1-1e-6),
                            batch['kp_targets'].to(self.device), reduction='none')
                        auxiliary_loss = (dim_loss * target_mask).sum() / target_mask.sum()
                        loss = loss + auxiliary_loss
                # L2 正则化已由 optimizer 的 weight_decay 承担，这里不再重复加

                loss.backward()
                torch.nn.utils.clip_grad_norm_(self.model.parameters(), max_norm=1.0)
                self.optimizer.step()

                total_loss += loss.item()
                total_answer_loss += answer_loss.item()
                total_kp_loss += auxiliary_loss.item()
                num_batches += 1

            avg_train_loss = total_loss / num_batches

            # 验证阶段
            val_loss, val_auc, val_acc = self._evaluate(val_loader)
            selection = val_auc if self.validation_auc_defined else -val_loss
            scheduler.step(selection)

            self.history['train_loss'].append(avg_train_loss)
            self.history['train_answer_loss'].append(total_answer_loss / num_batches)
            self.history['train_kp_loss'].append(total_kp_loss / num_batches)
            self.history['val_loss'].append(val_loss)
            self.history['val_auc'].append(val_auc)
            self.history['val_acc'].append(val_acc)

            # 外部进度回调（用于后台训练实时汇报）
            if on_epoch is not None:
                on_epoch({
                    "epoch": epoch,
                    "epochs": epochs,
                    "train_loss": round(avg_train_loss, 4),
                    "val_loss": round(val_loss, 4),
                    "val_auc": round(val_auc, 4),
                    "val_auc_defined": self.validation_auc_defined,
                    "selection_metric": self.selection_metric,
                    "val_acc": round(val_acc, 4),
                })

            if epoch % 10 == 0 or epoch == 1:
                print(f"Epoch {epoch}/{epochs} | "
                      f"Train Loss: {avg_train_loss:.4f} | "
                      f"Val Loss: {val_loss:.4f} | "
                      f"Val AUC: {val_auc:.4f} | "
                      f"Val Acc: {val_acc:.4f}")

            # 保存最佳模型
            if selection > best_selection:
                best_selection = selection
                best_val_auc = val_auc
                best_epoch = epoch
                if save_path:
                    torch.save(self.model.state_dict(), save_path)
                no_improve_count = 0
            else:
                no_improve_count += 1

            # Early stopping
            if no_improve_count >= patience:
                print(f"Early stopping at epoch {epoch} (no improvement for {patience} epochs)")
                break

        self.best_epoch = best_epoch
        print(f"\n训练完成！最佳验证AUC: {best_val_auc:.4f} @ epoch {best_epoch}")
        return self.history

    def _evaluate(self, val_loader: DataLoader) -> Tuple[float, float, float]:
        """评估模型"""
        self.model.eval()
        total_loss = 0
        num_batches = 0
        all_preds = []
        all_labels = []

        with torch.no_grad():
            for batch in val_loader:
                student_ids = batch['student_ids'].to(self.device)
                kp_ids = batch['kp_ids'].to(self.device)
                kp_masks = batch['kp_masks'].to(self.device)
                labels = batch['labels'].to(self.device)

                question_ids = batch.get('question_ids')
                pred_q = self.model.predict_question(student_ids, kp_ids, kp_masks,
                            question_ids.to(self.device) if question_ids is not None else None)
                loss = self.criterion(pred_q, labels)

                total_loss += loss.item()
                num_batches += 1
                all_preds.extend(pred_q.cpu().numpy())
                all_labels.extend(labels.cpu().numpy())

        avg_loss = total_loss / num_batches
        auc = compute_auc(all_preds, all_labels)
        acc = compute_accuracy(all_preds, all_labels)

        return avg_loss, auc, acc

    def evaluate_diagnosis_accuracy(self, test_data: Tuple,
                                    ground_truth_mastery: Optional[Dict] = None) -> Dict:
        """
        评估知识点诊断准确率

        如果有真实掌握度数据，计算诊断匹配度
        """
        self.model.eval()
        results = {
            'auc': 0.0,
            'accuracy': 0.0,
            'rmse': 0.0,
            'diagnosis_match_rate': None,
            'diagnosis_evaluated': False,
            'evaluation_task': 'answer_prediction',
        }

        val_dataset = AnswerDataset(*test_data)
        val_loader = DataLoader(val_dataset, batch_size=64, shuffle=False)

        # RMSE
        all_preds = []
        all_labels = []
        with torch.no_grad():
            for batch in val_loader:
                student_ids = batch['student_ids'].to(self.device)
                kp_ids = batch['kp_ids'].to(self.device)
                kp_masks = batch['kp_masks'].to(self.device)
                labels = batch['labels'].to(self.device)

                question_ids = batch.get('question_ids')
                pred_q = self.model.predict_question(student_ids, kp_ids, kp_masks,
                            question_ids.to(self.device) if question_ids is not None else None)
                all_preds.extend(pred_q.cpu().numpy())
                all_labels.extend(labels.cpu().numpy())

        auc, acc = compute_auc(all_preds, all_labels), compute_accuracy(all_preds, all_labels)
        results.update(auc=auc if len(np.unique(all_labels)) == 2 else None, accuracy=acc,
                       auc_defined=len(np.unique(all_labels)) == 2)
        results['rmse'] = compute_rmse(all_preds, all_labels)
        if ground_truth_mastery:
            from utils.diagnosis_evaluation import evaluate_weak_labels
            estimates = {int(sid): dict(zip([int(k) for k in values],
                         self.model.get_student_mastery(int(sid), [int(k) for k in values], self.device)))
                         for sid, values in ground_truth_mastery.items()}
            diagnosis = evaluate_weak_labels(estimates, ground_truth_mastery)
            results.update(diagnosis_evaluated=True, diagnosis_match_rate=diagnosis['match_rate'],
                           knowledge_point_diagnosis=diagnosis)

        print(f"\n评估结果:")
        print(f"  AUC: {auc:.4f}" if results['auc_defined'] else '  AUC: 未定义（测试集只有一个类别）')
        print(f"  Accuracy: {acc:.4f}")
        print(f"  RMSE: {results['rmse']:.4f}")

        return results

    def save_training_report(self, results: Dict, filepath: str = 'training_report.json'):
        """保存训练报告"""
        # 将所有numpy类型转为python原生类型
        def convert(obj):
            if isinstance(obj, (np.floating, np.float32, np.float64)):
                return float(obj)
            if isinstance(obj, (np.integer, np.int32, np.int64)):
                return int(obj)
            if isinstance(obj, np.ndarray):
                return obj.tolist()
            return obj

        def clean_dict(d):
            if isinstance(d, dict):
                return {k: clean_dict(v) for k, v in d.items()}
            elif isinstance(d, list):
                return [clean_dict(v) for v in d]
            else:
                return convert(d)

        report = {
            'training_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'model_params': int(sum(p.numel() for p in self.model.parameters())),
            'epochs_trained': len(self.history['train_loss']),
            'best_epoch': int(getattr(self, 'best_epoch', 0)),
            'final_train_loss': float(self.history['train_loss'][-1]),
            'final_val_loss': float(self.history['val_loss'][-1]),
            'train_val_gap': None,
            'final_train_answer_loss': self.history.get('train_answer_loss', [None])[-1],
            'final_train_kp_loss': self.history.get('train_kp_loss', [None])[-1],
            'loss_note': '训练总损失包含答题BCE与可用的KP维度BCE，且启用dropout；验证损失仅答题BCE，不直接解释二者之差为泛化差距',
            'selection_metric': getattr(self, 'selection_metric', 'validation_auc'),
            'validation_auc_defined': getattr(self, 'validation_auc_defined', True),
            'best_val_auc': float(max(self.history['val_auc'])),
            'evaluation_results': clean_dict(results),
        }
        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(f"训练报告已保存到 {filepath}")


def run_training_pipeline():
    """完整训练流程"""
    print("=" * 60)
    print("认知诊断模型训练")
    print("=" * 60)

    # 1. 构建知识图谱
    kg = KnowledgeGraph()
    kg.build_graph()
    kg.print_stats()

    # 2. 准备数据（优先加载合成示例考试数据，否则生成模拟数据）
    dp = DataProcessor(num_kp=len(kg.nodes))
    data_csv = os.path.join(os.path.dirname(__file__), '..', 'data', 'c_exam_data.csv')
    if os.path.exists(data_csv):
        print(f"\n[数据] 加载合成示例考试数据: {data_csv}")
        dp.load_from_csv(data_csv, kp_col='kp_ids')
    else:
        print(f"\n[数据] 未找到示例数据，生成模拟数据")
        dp.generate_mock_data(num_students=100, num_questions=50, kp_ids=kg.get_all_kp_ids())
    train, val, test, max_kp = dp.train_val_test_split()
    dp.source_type = 'synthetic' if os.path.basename(data_csv) == 'c_exam_data.csv' else 'unverified'

    # 3. 初始化模型（dropout 提高到 0.35 缓解过拟合）
    num_students = len(dp.student_map)
    model = CognitiveDiagnosisModel(
        num_students=num_students,
        num_kp=len(kg.nodes),
        embed_dim=64,
        adjacency_matrix=kg.adjacency_matrix,
        dropout=0.35, num_questions=len(dp.question_map)
    )

    # 4. 训练（降学习率、增强 L2 正则、更长训练+更严格早停）
    save_path = os.path.join(os.path.dirname(__file__), 'best_model.pth')
    trainer = ModelTrainer(model, device='cpu', lr=0.001, weight_decay=1e-4)
    trainer.train(train, val, epochs=200, batch_size=128, save_path=save_path, patience=20)

    # 5. 评估（加载验证集最优权重，保证评估结果与 best_val_auc 一致）
    if os.path.exists(save_path):
        # 兼容两种格式：训练直出的纯 state_dict，以及带元信息的 {state_dict, ...} 字典
        ck = torch.load(save_path, map_location='cpu', weights_only=True)
        sd = ck.get('state_dict') if isinstance(ck, dict) and 'state_dict' in ck else ck
        model.load_state_dict(sd)
        print(f"\n[评估] 已加载最佳模型权重: {save_path}")
    results = trainer.evaluate_diagnosis_accuracy(test)

    # 6. 保存报告
    report_path = os.path.join(os.path.dirname(__file__), 'training_report.json')
    trainer.save_training_report(results, report_path)
    from utils.diagnosis_state import publish_bundle
    from utils.answer_baseline import evaluate_answer_baseline
    import uuid
    report = json.loads(open(report_path, encoding='utf-8').read())
    report.update(source_type=dp.source_type, independent_test=True, real_classroom_validated=False,
                  split_protocol='student_question_grouped_known_students',
                  split_sizes={'train':len(train[0]), 'validation':len(val[0]), 'test':len(test[0])},
                  answer_prediction_baseline=evaluate_answer_baseline(train, test))
    publish_bundle(os.path.join(os.path.dirname(__file__), '..', 'data'),
                   'cli-' + uuid.uuid4().hex[:12], dp, kg, model, report)

    # 7. 展示诊断结果
    print("\n" + "=" * 60)
    print("诊断结果示例")
    print("=" * 60)
    all_kp_ids = kg.get_all_kp_ids()
    for sid in [1, 2, 3]:
        mastery = model.get_student_mastery(sid, all_kp_ids)
        print(f"\n学生{sid}的知识掌握度:")
        # 按掌握度排序
        kp_mastery = [(all_kp_ids[i], mastery[i]) for i in range(len(all_kp_ids))]
        kp_mastery.sort(key=lambda x: x[1], reverse=True)
        for kp_id, m in kp_mastery[:5]:
            print(f"  ✅ {kg.get_kp_name(kp_id)}: {m:.3f}")
        print("  ---")
        for kp_id, m in kp_mastery[-3:]:
            print(f"  ❌ {kg.get_kp_name(kp_id)}: {m:.3f}")

    return model, kg, dp


if __name__ == "__main__":
    model, kg, dp = run_training_pipeline()
