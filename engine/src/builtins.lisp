;;;; builtins.lisp — 内建函数注册
;;;;
;;;; 所有 subr 都是 (lambda (args-literal-list) value)，args 为求值后的实参列表。
;;;;
;;;; M1 /* 基础：
;;;;   算术 / 比较 / 谓词 / cons 与列表 / 字符串 / 类型 / 输入输出 / apply+mapcar+eval。
;;;;   数字语义：整数按 32 位有符号回绕，双精度浮点参与即转浮点。
(in-package #:atlisp)

;;; – 注册表：AL 符号 → subr 对象
(defvar *builtin-table* (make-hash-table :test #'eq))

(defun register-subr (name cl-fn)
  "以 AutoLISP 名注册 CL 函数。cl-fn 形如 (lambda (args) value)。"
  (let ((sym (al-int name)))
    (setf (gethash sym *builtin-table*)
          (make-subr :name sym :fn cl-fn))
    sym))

(defmacro defsubr (name (args-var) &body body)
  "定义 AutoLISP 内建：实参列表绑定到 ARGS-VAR。"
  `(register-subr ,name (lambda (,args-var) ,@body)))

;;; ── 数字工具 ────────────────────────────────────────────────────────────────

(declaim (inline al-i32-wrap))
(defun al-i32-wrap (n)
  "32 位有符号回绕。"
  (let ((u (ldb (byte 32 0) n)))
    (if (>= u #x80000000) (- u #x100000000) u)))

(defun al-num2 (a b)
  "统一数值类型：任一浮点 → double-float 对。"
  (if (or (floatp a) (floatp b))
      (values (float a 1d0) (float b 1d0) t)
      (values a b nil)))

;;; ── 算术 ─────────────────────────────────────────────────────────────────────

(defsubr "+" (args)
  (let ((acc (if args 0 0)))
    (declare (type integer acc))
    (dolist (a args)
      (cond
        ((floatp a) (setf acc (float a 1d0)) (return (reduce #'+ (cons acc args))))
        (t (incf acc a))))
    (if (floatp acc) acc (al-i32-wrap acc))))

(defsubr "-" (args)
  (cond
    ((null args) 0)
    ((null (cdr args)) (let ((a (car args)))
                         (if (floatp a) (- a) (al-i32-wrap (- a)))))
    (t (let ((acc (car args)))
         (dolist (a (cdr args))
           (if (and (not (floatp acc)) (floatp a))
               (return (reduce #'- (cons (float acc 1d0) (cdr args))))
               (setf acc (- acc a))))
         (if (floatp acc) acc (al-i32-wrap acc))))))

(defsubr "*" (args)
  (let ((acc 1))
    (dolist (a args)
      (if (floatp a)
          (return (reduce #'* (cons (float acc 1d0) args)))
          (setf acc (* acc a))))
    (if (floatp acc) acc (al-i32-wrap acc))))

(defun al-div (a b)
  "AutoLISP 除法：整数÷整数 → 整数（截断），含浮点 → 浮点。"
  (if (or (floatp a) (floatp b))
      (/ (float a 1d0) (float b 1d0))
      (if (zerop b) (error "Divide by zero") (truncate a b))))

(defsubr "/" (args)
  (cond
    ((null args) 0)
    ((null (cdr args)) (let ((a (car args))) (al-div 1 a)))
    (t (let ((acc (car args)))
         (dolist (a (cdr args)) (setf acc (al-div acc a)))
         acc))))

(defsubr "1+" (args) (let ((a (car args)))
                     (if (floatp a) (+ a 1.0d0) (al-i32-wrap (1+ a)))))
(defsubr "1-" (args) (let ((a (car args)))
                     (if (floatp a) (- a 1.0d0) (al-i32-wrap (1- a)))))

(defsubr "rem" (args) (destructuring-bind (a b) args
                       (if (or (floatp a) (floatp b)) (rem a b) (al-i32-wrap (rem a b)))))
(defsubr "abs" (args) (let ((a (first args))) (if (floatp a) (abs a) (al-i32-wrap (abs a)))))
(defsubr "max" (args) (reduce #'max args))
(defsubr "min" (args) (reduce #'min args))
(defsubr "fix" (args) (floor (first args)))
(defsubr "float" (args) (float (first args) 1d0))

(defun al-bitop (op args)
  (al-i32-wrap (reduce op (mapcar (lambda (x) (floor x)) args))))

(defsubr "logand" (args) (al-bitop #'logand args))
(defsubr "logior" (args) (al-bitop #'logior args))
(defsubr "logxor" (args) (al-bitop #'logxor args))
(defun al-lsh (val n) (if (>= n 0) (al-i32-wrap (ash val n)) (al-i32-wrap (ash val n))))
(defsubr "lsh" (args) (apply #'al-lsh args))

;;; ── 比较 ─────────────────────────────────────────────────────────────────────

(defun al-rel (op rlist first)
  "变参比较 op：要求所有相邻对满足 op 才返回 T。first 表示单参时（比较数与0？AutoLISP：单参取 T）。"
  (if (< (length rlist) 2) t
      (every (lambda (a b)
               (if (and (numberp a) (numberp b))
                   (if (or (floatp a) (floatp b))
                       (funcall op (float a 1d0) (float b 1d0))
                       (funcall op a b))
                   (and (stringp a) (stringp b)
                        (funcall op a b))))
             rlist (cdr rlist))))

(defsubr "=" (args)
  (or (null args)
      (every (lambda (a b) (al-eq-num a b)) args (cdr args))))
(defsubr "/=" (args)
  (and args
       (every (lambda (a b) (not (al-eq-num a b))) args (cdr args))))
(defsubr "<" (args) (al-rel #'< args nil))
(defsubr "<=" (args) (al-rel #'<= args nil))
(defsubr ">" (args) (al-rel #'> args nil))
(defsubr ">=" (args) (al-rel #'>= args nil))

(defun al-eq-num (a b)
  "= 的语义：两数相等（int/real 混合比较数值），两字符/串相等。"
  (cond
    ((and (numberp a) (numberp b)) (if (or (floatp a) (floatp b)) (= (float a 1d0) (float b 1d0)) (= a b)))
    ((and (stringp a) (stringp b)) (string= a b))
    ((and a b (symbolp a) (symbolp b)) t)
    (t (eql a b))))

;;; ── 谓词 ─────────────────────────────────────────────────────────────────────

(defsubr "atom" (args) (not (al-cons-p (first args))))
(defsubr "null" (args) (null (first args)))
(defsubr "listp" (args) (al-list-p (first args)))
(defsubr "consp" (args) (al-cons-p (first args)))
(defsubr "numberp" (args) (numberp (first args)))
(defsubr "integerp" (args) (integerp (first args)))
(defsubr "realp" (args) (floatp (first args)))
(defsubr "stringp" (args) (stringp (first args)))
(defsubr "symbolp" (args) (symbolp (first args)))
(defsubr "vl-stringp" (args) (stringp (first args)))
(defsubr "vl-symbolp" (args) (symbolp (first args)))
(defsubr "zerop" (args) (and (numberp (first args)) (zerop (first args))))
(defsubr "minusp" (args) (and (numberp (first args)) (minusp (first args))))
(defsubr "boundp" (args) (if (and (first args) (symbolp (first args)))
                             (nth-value 1 (gethash (first args) *dyn-bindings*))
                             nil))

(defun al-type-of (x)
  (al-int nil))
(defsubr "type" (args)
  (let ((x (first args)))
    (cond ((null x) (al-int "NIL"))
          ((eq x t) (al-int "T"))
          ((integerp x) (al-int "INT"))
          ((floatp x) (al-int "REAL"))
          ((stringp x) (al-int "STR"))
          ((symbolp x) (al-int "SYM"))
          ((file-obj-p x) (al-int "FILE"))
          ((fn-p x) (al-int "FUN"))
          ((subr-p x) (al-int "SUBR"))
          ((cad-stub-p x) (al-int (string-upcase (string (cad-stub-kind x)))))
          ((al-cons-p x) (al-int "LIST"))
          (t (al-int "UNKNOWN")))))

;;; ── cons 与列表 ───────────────────────────────────────────────────────────────

(defsubr "cons" (args) (destructuring-bind (a b) args (cons a b)))
(defsubr "car" (args) (let ((l (first args))) (if (al-cons-p l) (car l) nil)))
(defsubr "cdr" (args) (let ((l (first args))) (if (al-cons-p l) (cdr l) nil)))

(defmacro def-car-cdr (name ops)
  "生成 caar/cadr/cdr 族。ops 为字符列表：A=car C=cdr。"
  `(defsubr ,name (args)
     (let ((l (first args)))
       ,(reduce (lambda (acc op)
                  (if (char= op #\A) `(if (al-cons-p ,acc) (car ,acc) nil)
                      `(if (al-cons-p ,acc) (cdr ,acc) nil)))
                (reverse ops)
                :initial-value 'l))))

(def-car-cdr "caar" "AA")
(def-car-cdr "cadr" "DA")
(def-car-cdr "cdar" "AD")
(def-car-cdr "cddr" "DD")
(def-car-cdr "caaar" "AAA")
(def-car-cdr "caadr" "DAA")
(def-car-cdr "cadar" "ADA")
(def-car-cdr "caddr" "DDA")
(def-car-cdr "cdaar" "AAD")
(def-car-cdr "cdadr" "DAD")
(def-car-cdr "cddar" "ADD")
(def-car-cdr "cdddr" "DDD")

(defsubr "list" (args) (copy-list args))
(defsubr "length" (args) (let ((l (first args)))
                          (if (al-cons-p l) (loop for x in l count t) 0)))
(defsubr "nth" (args) (destructuring-bind (n l) args (if (and (integerp n) (al-cons-p l) (>= n 0) (< n (length l))) (nth n l) nil)))
(defsubr "last" (args) (car (last (first args))))
(defsubr "member" (args)
  (let ((x (first args)) (l (second args)))
    (member x l :test #'al-eq-num)))
(defsubr "assoc" (args)
  (let ((key (first args)) (alist (second args)))
    (assoc key alist :test #'al-eq-num)))
(defsubr "append" (args)
  (let ((res (car (last args))))
    (declare (ignore res))
    (reduce #'append (remove nil args) :initial-value nil)))
(defsubr "reverse" (args) (reverse (first args)))
(defsubr "subst" (args) (destructuring-bind (new old lst) args (subst new old lst :test #'equal)))
(defsubr "vl-remove" (args) (destructuring-bind (x l) args (remove x l :test #'equal)))

;;; ── 字符串 ──────────────────────────

(defsubr "strcat" (args) (apply #'concatenate 'string args))
(defsubr "strlen" (args) (if (stringp (first args)) (length (first args)) 0))
(defsubr "substr" (args)
  (let ((s (first args)) (start (second args)) (len (third args)))
    (let ((n (length s)))
      (setf start (if (and (integerp start) (plusp start)) start 1))
      (when (> start n) "")
      (let ((beg (1- start)))
        (if (and len (integerp len) (<= (+ beg len) n))
            (subseq s beg (+ beg len))
            (subseq s beg))))))

(defsubr "strcase" (args)
  "AutoLISP strcase：默认转大写；第二参非 nil（通常 T）转小写。"
  (let ((s (first args)) (down (second args)))
    (if down (string-downcase s) (string-upcase s))))

(defun al-trim (s)
  (string-trim '(#\Space #\Tab #\Return #\Newline) s))

(defsubr "strtrim" (args) (al-trim (first args)))
(defsubr "strleft" (args) (destructuring-bind (s n) args
                            (let ((m (min n (length s)))) (subseq s 0 m))))
(defsubr "strright" (args) (destructuring-bind (s n) args
                             (let ((m (min n (length s)))) (subseq s (- (length s) m)))))

(defsubr "atoi" (args) (or (ignore-errors (parse-integer (al-trim (first args)) :junk-allowed t)) 0))
(defsubr "atof" (args)
  (or (ignore-errors (coerce (read-from-string (al-trim (first args))) 'double-float)) 0.0d0))
(defsubr "itoa" (args) (princ-to-string (first args)))
(defsubr "ascii" (args) (if (stringp (first args)) (char-code (char (first args) 0)) 0))
(defsubr "chr" (args) (string (code-char (first args))))

;;; ── 输入输出 ─────────────────────────────────────────────────────────────────

(defsubr "princ" (args) (let ((x (and args (first args)))) (al-print x) x))
(defsubr "print" (args) (let ((x (and args (first args)))) (al-print x) x))
(defsubr "prin1" (args) (let ((x (and args (first args)))) (write x :escape t) x))
(defsubr "terpri" (args) (terpri) nil)
(defsubr "princ-to-string" (args) (al-to-string (first args)))
(defsubr "prin1-to-string" (args) (prin1-to-string (first args)))
(defsubr "prompt" (args) (let ((s (first args))) (princ s) s))

;;; ── 函数应用 ─────────────────────────────────────────────────────────────────

(defsubr "apply" (args)
  (let ((f (first args)) (lst (second args)))
    (al-call (al-as-function f) lst)))

(defsubr "funcall" (args)
  (al-call (al-as-function (first args)) (rest args)))

(defsubr "mapcar" (args)
  (let ((f (al-as-function (first args)))
        (lists (rest args)))
    (when lists
      (let ((n (apply #'min (mapcar (lambda (l) (if (al-cons-p l) (length l) 0))
                                    lists))))
        (loop for i below n
              collect (al-call f (mapcar (lambda (l) (nth i l)) lists)))))))

(defsubr "eval" (args) (al-eval-form (first args)))

;;; ── set / VLISP 兼容占位 ───────────────────────────────────────────────────

(defsubr "set" (args)
  (destructuring-bind (sym val) args
    (when (symbolp sym)
      (al-setq sym val))
    val))

(defsubr "vl-acad-defun" (args) (first args))
(defsubr "vl-load-com" (args) (first args))

;;; ── 断言 / 错误（headless 测试 `atlispcc test` / `run` 用）──────────────────

(defun al-assert-message (args index default)
  (let ((m (and (> (length args) index) (nth index args))))
    (if m (format nil "~a" m) default)))

(defun al-test-equal (a b)
  (cond
    ((and (numberp a) (numberp b)) (al-eq-num a b))
    ((and (al-cons-p a) (al-cons-p b))
     (and (al-test-equal (car a) (car b)) (al-test-equal (cdr a) (cdr b))))
    (t (equal a b))))

(defsubr "error" (args)
  (error "~a" (or (and args (format nil "~a" (first args))) "error")))

(defsubr "assert-true" (args)
  (if (first args)
      t
      (error "~a" (al-assert-message args 1 "assertion failed: expected non-nil"))))

(defsubr "assert" (args)
  (if (first args)
      t
      (error "~a" (al-assert-message args 1 "assertion failed: expected non-nil"))))

(defsubr "assert-nil" (args)
  (if (null (first args))
      t
      (error "~a" (al-assert-message args 1 "assertion failed: expected nil"))))

(defsubr "assert-equal" (args)
  (let ((expected (first args))
        (actual (second args)))
    (if (al-test-equal expected actual)
        t
        (error "~a"
               (al-assert-message
                args 2
                (format nil "assertion failed: expected ~a, got ~a"
                        (al-to-string expected) (al-to-string actual)))))))

;;; ── 其它 ─────────────────────────────────────────────────────────────────────

(defsubr "eq" (args) (eq (first args) (second args)))
(defsubr "equal" (args) (equal (first args) (second args)))
(defsubr "not" (args) (null (first args)))

;;; ── VLISP 常用函数（vl-string-*/vl-*/wcmatch/catch-all）────────────────────

(defun al-string-list (args)
  "把 AutoLISP 字符串/字符列表规范化为 CL 字符列表。"
  (let ((x (first args)))
    (cond
      ((stringp x) (coerce x 'list))
      ((null x) nil)
      ((listp x) (mapcar (lambda (c) (if (characterp c) c (code-char (or c 32)))) x))
      (t nil))))

(defun al-list-string (chars)
  (coerce (mapcar (lambda (c) (if (characterp c) c (code-char (or c 32)))) chars) 'string))

(defsubr "vl-string->list" (args) (mapcar #'char-code (al-string-list args)))
(defsubr "vl-list->string" (args) (al-list-string (first args)))

(defsubr "vl-string-search" (args)
  (let* ((needle (first args)) (hay (second args))
         (start (if (integerp (third args)) (max 0 (third args)) 0)))
    (when (and (stringp needle) (stringp hay))
      (let ((found (search needle hay :start2 (min start (length hay)))))
        (and found (>= found 0) found)))))

(defsubr "vl-string-subst" (args)
  (destructuring-bind (new old str &optional start) args
    (if (and (stringp new) (stringp old) (stringp str))
        (let* ((st (if (integerp start) (max 0 (min start (length str))) 0))
               (pos (search old str :start2 st)))
          (if pos
              (concatenate 'string (subseq str 0 pos) new (subseq str (+ pos (length old))))
              str))
        (if (stringp str) str ""))))

(defun al-trim-chars (chars x)
  (if (stringp chars)
      (coerce chars 'list)
      (let ((out '()))
        (dolist (c (if (listp chars) chars nil))
          (push (if (characterp c) c (code-char (or c 32))) out))
        (nreverse out))))

(defsubr "vl-string-trim" (args)
  (let* ((chars (first args)) (s (second args)) (set (al-trim-chars chars s)))
    (if (stringp s) (string-trim set s) s)))

(defsubr "vl-string-left-trim" (args)
  (let* ((chars (first args)) (s (second args)) (set (al-trim-chars chars s)))
    (if (stringp s) (string-left-trim set s) s)))

(defsubr "vl-string-right-trim" (args)
  (let* ((chars (first args)) (s (second args)) (set (al-trim-chars chars s)))
    (if (stringp s) (string-right-trim set s) s)))

(defsubr "vl-string-elt" (args)
  (let ((s (first args)) (pos (second args)))
    (if (and (stringp s) (integerp pos) (>= pos 0) (< pos (length s)))
        (char-code (char s pos))
        nil)))

(defun al-char-code-arg (x)
  (cond ((characterp x) (char-code x))
        ((integerp x) x)
        (t nil)))

(defsubr "vl-string-position" (args)
  (let* ((code (al-char-code-arg (first args)))
         (s (second args))
         (start (if (integerp (third args)) (third args) 0))
         (from-end (fourth args)))
    (when (and code (stringp s) (<= 0 code (1- char-code-limit)))
      (let ((ch (code-char code)))
        (when ch
          (let* ((n (length s))
                 (st (max 0 (min n start)))
                 (pos (if from-end
                          (position ch s :start st :from-end t)
                          (position ch s :start st))))
            pos))))))

(defsubr "vl-string-mismatch" (args)
  (let ((s1 (first args)) (s2 (second args))
        (p1 (third args)) (p2 (fourth args))
        (ignore-case (fifth args)))
    (if (and (stringp s1) (stringp s2))
        (let ((i (max 0 (if (integerp p1) p1 0)))
              (j (max 0 (if (integerp p2) p2 0)))
              (n1 (length s1)) (n2 (length s2))
              (count 0))
          (loop while (and (< i n1) (< j n2)
                           (if ignore-case
                               (char-equal (char s1 i) (char s2 j))
                               (char= (char s1 i) (char s2 j))))
                do (incf count) (incf i) (incf j))
          count)
        0)))

(defsubr "vl-string-translate" (args)
  (destructuring-bind (source target str) args
    (if (and (stringp source) (stringp target) (stringp str))
        (let ((map (make-hash-table :test #'eql))
              (out (make-string-output-stream)))
          (loop for i from 0 below (length source)
                for ch = (char source i)
                do (unless (nth-value 1 (gethash ch map))
                     (setf (gethash ch map)
                           (if (< i (length target))
                               (char target i)
                               :delete))))
          (loop for ch across str
                do (multiple-value-bind (to found) (gethash ch map)
                     (cond ((not found) (write-char ch out))
                           ((eq to :delete) nil)
                           (t (write-char to out)))))
          (get-output-stream-string out))
        (if (stringp str) str ""))))

(defsubr "vl-member-if" (args)
  (let ((f (al-as-function (first args))) (l (second args)))
    (member-if (lambda (x) (al-call f (list x))) l)))

(defsubr "vl-member-if-not" (args)
  (let ((f (al-as-function (first args))) (l (second args)))
    (member-if-not (lambda (x) (al-call f (list x))) l)))

(defsubr "vl-list*" (args)
  (if (null args)
      nil
      (let ((acc (car (last args))))
        (dolist (x (reverse (butlast args)) acc)
          (setf acc (cons x acc))))))

(defsubr "vl-list-length" (args)
  (let ((l (first args)) (n 0))
    (loop while (al-cons-p l) do (incf n) (setf l (cdr l)))
    (if (null l) n nil)))

(defsubr "vl-consp" (args) (al-cons-p (first args)))

(defsubr "vl-position" (args)
  (let ((x (first args)) (l (second args)) (idx 0) (found nil))
    (dolist (item l)
      (when (and (not found) (al-eq-num x item)) (setf found idx))
      (incf idx))
    found))

(defsubr "vl-every" (args)
  (let ((f (al-as-function (first args))) (lists (rest args)))
    (if (null lists)
        t
        (let ((n (apply #'min (mapcar (lambda (l) (if (al-cons-p l) (length l) 0)) lists))))
          (loop for i below n
                always (al-call f (mapcar (lambda (l) (nth i l)) lists)))))))

(defsubr "vl-some" (args)
  (let ((f (al-as-function (first args))) (lists (rest args)))
    (if (null lists)
        nil
        (let ((n (apply #'min (mapcar (lambda (l) (if (al-cons-p l) (length l) 0)) lists))))
          (loop for i below n
                for v = (al-call f (mapcar (lambda (l) (nth i l)) lists))
                when v return v)))))

(defsubr "vl-remove-if" (args)
  (let ((f (al-as-function (first args))) (l (second args)))
    (remove-if (lambda (x) (al-call f (list x))) l)))

(defsubr "vl-remove-if-not" (args)
  (let ((f (al-as-function (first args))) (l (second args)))
    (remove-if-not (lambda (x) (al-call f (list x))) l)))

(defun al-wc-split-patterns (pattern)
  "按未转义逗号拆分 wcmatch 模式（方括号内逗号不拆）。"
  (let ((parts '()) (start 0) (i 0) (n (length pattern)) (in-class nil))
    (loop while (< i n) do
      (let ((ch (char pattern i)))
        (cond
          ((or (char= ch #\`) (char= ch #\\))
           (incf i 2))
          ((char= ch #\[) (setf in-class t) (incf i))
          ((char= ch #\]) (setf in-class nil) (incf i))
          ((and (char= ch #\,) (not in-class))
           (push (subseq pattern start i) parts)
           (incf i)
           (setf start i))
          (t (incf i)))))
    (push (subseq pattern start (min n (length pattern))) parts)
    (nreverse parts)))

(defun al-wc-compile (pattern)
  "把单段 wcmatch 模式编译为 (:negate bool :tokens list)。
   支持 * ? # @ . [abc] [a-z] [~abc] 前缀 ~ 否定 以及 ` / \\ 转义。"
  (let ((negate nil) (i 0) (n (length pattern)) (tokens '()))
    (when (and (> n 0) (char= (char pattern 0) #\~))
      (setf negate t i 1))
    (loop while (< i n) do
      (let ((ch (char pattern i)))
        (cond
          ((or (char= ch #\`) (char= ch #\\))
           (if (< (1+ i) n)
               (progn (push (list :literal (char pattern (1+ i))) tokens)
                      (incf i 2))
               (incf i)))
          ((char= ch #\*) (push :star tokens) (incf i))
          ((char= ch #\?) (push :any tokens) (incf i))
          ((char= ch #\#) (push :digit tokens) (incf i))
          ((char= ch #\@) (push :alpha tokens) (incf i))
          ((char= ch #\.) (push :nonalnum tokens) (incf i))
          ((char= ch #\[)
           (let ((j (1+ i)) (neg nil) (ranges '()) (chars '()) (closed nil))
             (when (and (< j n) (char= (char pattern j) #\~))
               (setf neg t)
               (incf j))
             (loop while (< j n) do
               (let ((c (char pattern j)))
                 (cond
                   ((char= c #\])
                    (setf closed t)
                    (incf j)
                    (return))
                   ((or (char= c #\`) (char= c #\\))
                    (if (< (1+ j) n)
                        (progn (push (char pattern (1+ j)) chars)
                               (incf j 2))
                        (incf j)))
                   (t
                    (if (and (< (+ j 2) n)
                             (char= (char pattern (1+ j)) #\-)
                             (char/= (char pattern (+ j 2)) #\]))
                        (progn (push (cons c (char pattern (+ j 2))) ranges)
                               (incf j 3))
                        (progn (push c chars)
                               (incf j)))))))
             (if closed
                 (progn (push (list :class neg ranges chars) tokens)
                        (setf i j))
                 (progn (push (list :literal #\[) tokens)
                        (incf i)))))
          (t (push (list :literal ch) tokens) (incf i)))))
    (list :negate negate :tokens (nreverse tokens))))

(defun al-wc-class-match (tok ch)
  (let ((neg (second tok))
        (ranges (third tok))
        (chars (fourth tok)))
    (let ((hit (or (member ch chars :test #'char=)
                   (some (lambda (r)
                           (and (char<= (car r) ch) (char<= ch (cdr r))))
                         ranges))))
      (if neg (not hit) hit))))

(defun al-wc-match-tokens (tokens str)
  (labels ((m (ti si)
             (cond
               ((>= ti (length tokens)) (>= si (length str)))
               (t
                (let ((tok (nth ti tokens))
                      (ch (and (< si (length str)) (char str si))))
                  (cond
                    ((eq tok :star)
                     (loop for k from si to (length str)
                           when (m (1+ ti) k) return t
                           finally (return nil)))
                    ((eq tok :any) (and ch (m (1+ ti) (1+ si))))
                    ((eq tok :digit)
                     (and ch (not (null (digit-char-p ch))) (m (1+ ti) (1+ si))))
                    ((eq tok :alpha)
                     (and ch (alpha-char-p ch) (m (1+ ti) (1+ si))))
                    ((eq tok :nonalnum)
                     (and ch (not (alphanumericp ch)) (m (1+ ti) (1+ si))))
                    ((and (consp tok) (eq (car tok) :class))
                     (and ch (al-wc-class-match tok ch) (m (1+ ti) (1+ si))))
                    ((and (consp tok) (eq (car tok) :literal))
                     (and ch (char= (second tok) ch) (m (1+ ti) (1+ si))))
                    (t nil)))))))
    (m 0 0)))

(defun al-wc-match-one (pattern str)
  (let* ((compiled (al-wc-compile pattern))
         (negate (getf compiled :negate))
         (tokens (getf compiled :tokens))
         (hit (al-wc-match-tokens tokens str)))
    (if negate (not hit) hit)))

(defsubr "wcmatch" (args)
  "AutoLISP 通配匹配：大小写敏感，支持逗号分隔多模式与字符类。"
  (let ((str (first args)) (pattern (second args)))
    (if (and (stringp str) (stringp pattern))
        (not (null (some (lambda (pat) (al-wc-match-one pat str))
                         (al-wc-split-patterns pattern))))
        nil)))

(defsubr "vl-prin1-to-string" (args)
  (let ((x (first args)))
    (cond ((stringp x) (prin1-to-string x))
          ((null x) "nil")
          ((eq x t) "T")
          ((symbolp x) (symbol-name x))
          (t (prin1-to-string x)))))

(defsubr "vl-princ-to-string" (args) (al-to-string (first args)))

(defsubr "vl-catch-all-apply" (args)
  (let ((f (first args)) (arglist (second args)))
    (handler-case (al-call (al-as-function f) (or arglist nil))
      (error (e) (make-cad-stub :kind 'VL-CATCH-ALL-ERROR :detail (format nil "~a" e))))))

(defsubr "vl-catch-all-error-p" (args)
  (let ((x (first args)))
    (and (cad-stub-p x) (eq (cad-stub-kind x) 'VL-CATCH-ALL-ERROR))))

(defsubr "vl-catch-all-error-message" (args)
  (let ((x (first args)))
    (if (and (cad-stub-p x) (eq (cad-stub-kind x) 'VL-CATCH-ALL-ERROR))
        (cad-stub-detail x)
        "")))

(defsubr "vl-symbol-name" (args)
  (let ((x (first args))) (if (symbolp x) (symbol-name x) nil)))

(defsubr "vl-symbol-value" (args)
  (let ((x (first args)))
    (if (symbolp x)
        (al-value x)
        (error "参数类型错误: symbolp ~a" x))))

;;; ── 几何（点 = (x y [z]) 列表）──────────────────────────────────────────────

(defun al-point-coords (p)
  "AutoLISP 点 (x y [z]) → 坐标列表（缺省 z=0）。"
  (list (float (or (car p) 0) 1d0)
        (float (or (cadr p) 0) 1d0)
        (float (or (caddr p) 0) 1d0)))

(defsubr "distance" (args)
  (destructuring-bind (p1 p2) args
    (let ((a (al-point-coords p1))
          (b (al-point-coords p2)))
      (sqrt (+ (expt (- (first a) (first b)) 2)
               (expt (- (second a) (second b)) 2)
               (expt (- (third a) (third b)) 2))))))

(defsubr "angle" (args)
  (destructuring-bind (p1 p2) args
    (let ((a (al-point-coords p1))
          (b (al-point-coords p2)))
      (atan (- (second b) (second a))
            (- (first b) (first a))))))

(defsubr "polar" (args)
  (destructuring-bind (p ang dist) args
    (let ((a (al-point-coords p)))
      (list (+ (first a) (* (float dist 1d0) (cos (float ang 1d0))))
            (+ (second a) (* (float dist 1d0) (sin (float ang 1d0))))))))

(defun register-core-builtins ()
  "当前已用 defsubr 自动注册；此函数仅作文档/兼容入口。"
  t)
