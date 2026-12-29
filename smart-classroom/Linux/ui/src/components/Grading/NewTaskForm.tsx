import React, { useEffect, useRef, useState } from 'react';
import { toErrorMessage } from './gradingUtils';
import { useTranslation } from 'react-i18next';
import {
  gradingListRubrics,
  gradingUploadRubric,
  gradingCreateTask,
  gradingUploadPapers,
} from '../../services/api';
import type { GradingRubricInfo } from '../../services/api';
import RubricEditor from './RubricEditor';

interface NewTaskFormProps {
  onTaskCreated: () => void;
}

const NewTaskForm: React.FC<NewTaskFormProps> = ({ onTaskCreated }) => {
  const { t } = useTranslation();

  const [rubrics, setRubrics] = useState<GradingRubricInfo[]>([]);
  const [rubricPath, setRubricPath] = useState<string>('');
  const [papers, setPapers] = useState<File[]>([]);

  const [loadingRubrics, setLoadingRubrics] = useState<boolean>(false);
  const [uploading, setUploading] = useState<boolean>(false);
  const [submitting, setSubmitting] = useState<boolean>(false);
  const [error, setError] = useState<string>('');
  const [editorOpen, setEditorOpen] = useState<boolean>(false);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const paperInputRef = useRef<HTMLInputElement | null>(null);

  const loadRubrics = async (selectPath?: string) => {
    setLoadingRubrics(true);
    setError('');
    try {
      const res = await gradingListRubrics();
      const list = res.rubrics || [];
      setRubrics(list);
      if (selectPath) {
        setRubricPath(selectPath);
      } else if (!rubricPath && list.length > 0) {
        setRubricPath(list[0].rubric_path);
      }
    } catch (e) {
      setError(toErrorMessage(e));
    } finally {
      setLoadingRubrics(false);
    }
  };

  useEffect(() => {
    loadRubrics();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (fileInputRef.current) fileInputRef.current.value = '';
    if (!file) return;
    setUploading(true);
    setError('');
    try {
      const res = await gradingUploadRubric(file);
      await loadRubrics(res.rubric_path);
    } catch (err) {
      setError(toErrorMessage(err));
    } finally {
      setUploading(false);
    }
  };

  const handlePickPapers = (e: React.ChangeEvent<HTMLInputElement>) => {
    setPapers(Array.from(e.target.files || []));
    if (paperInputRef.current) paperInputRef.current.value = '';
    setError('');
  };

  const handleStart = async () => {
    if (papers.length === 0) {
      setError(t('grading.form.needPapers', 'Please select at least one PDF.'));
      return;
    }
    setSubmitting(true);
    setError('');
    try {
      const uploaded = await gradingUploadPapers(papers);
      await gradingCreateTask({
        paper_path: uploaded.paper_path,
        rubric_path: rubricPath || undefined,
      });
      onTaskCreated();
      setPapers([]);
    } catch (err) {
      setError(toErrorMessage(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="grading-newtask">
      <h3 className="grading-section-title">{t('grading.form.title', 'New grading task')}</h3>

      <div className="grading-form-row">
        <label className="grading-form-label">{t('grading.form.rubric', 'Rubric')}</label>
        <div className="grading-form-control">
          <select
            className="grading-select"
            value={rubricPath}
            onChange={(e) => setRubricPath(e.target.value)}
            disabled={loadingRubrics || rubrics.length === 0}
          >
            {rubrics.length === 0 && (
              <option value="">{t('grading.form.noRubric', 'No rubric available')}</option>
            )}
            {rubrics.map((r) => (
              <option key={r.rubric_path} value={r.rubric_path}>
                {r.filename}
              </option>
            ))}
          </select>
        </div>
        <div className="grading-form-btns">
          <button
            className="grading-btn grading-btn-secondary"
            onClick={() => fileInputRef.current?.click()}
            disabled={uploading}
          >
            {uploading ? t('grading.form.uploading', 'Uploading...') : t('grading.form.upload', 'Upload')}
          </button>
          <button
            className="grading-btn grading-btn-secondary"
            onClick={() => setEditorOpen(true)}
            disabled={!rubricPath}
            title={rubricPath ? undefined : t('grading.form.editDisabledHint', 'Select a rubric first')}
          >
            {t('grading.form.edit', 'Edit')}
          </button>
        </div>
        <input
          ref={fileInputRef}
          type="file"
          style={{ display: 'none' }}
          onChange={handleUpload}
        />
      </div>

      <div className="grading-form-row">
        <label className="grading-form-label">{t('grading.form.papers', 'Papers')}</label>
        <div className="grading-form-control">
          <input
            className="grading-input"
            type="text"
            readOnly
            value={papers.length === 0
              ? ''
              : papers.length === 1
                ? papers[0].name
                : t('grading.form.papersSelected', '{{count}} files selected', { count: papers.length })}
            placeholder={t('grading.form.noPapers', 'No PDF selected')}
            title={papers.map((f) => f.name).join('\n')}
            onClick={() => paperInputRef.current?.click()}
          />
        </div>
        <div className="grading-form-btns">
          <button
            className="grading-btn grading-btn-secondary"
            onClick={() => paperInputRef.current?.click()}
            disabled={submitting}
          >
            {t('grading.form.browse', 'Browse')}
          </button>
          <button
            className="grading-btn grading-btn-start"
            onClick={handleStart}
            disabled={submitting || !rubricPath || papers.length === 0}
          >
            {submitting ? t('grading.form.starting', 'Starting...') : t('grading.form.start', 'Start')}
          </button>
        </div>
        <input
          ref={paperInputRef}
          type="file"
          accept=".pdf,application/pdf"
          multiple
          style={{ display: 'none' }}
          onChange={handlePickPapers}
        />
      </div>
      <div className="grading-form-hint">
        {t('grading.form.papersHint', 'One PDF per student; the file name is used as the student name.')}
      </div>

      {error && <div className="grading-error">{error}</div>}

      {editorOpen && rubricPath && (
        <RubricEditor
          filename={rubrics.find((r) => r.rubric_path === rubricPath)?.filename ?? rubricPath.split(/[\\/]/).pop() ?? rubricPath}
          onClose={() => setEditorOpen(false)}
        />
      )}
    </div>
  );
};

export default NewTaskForm;
