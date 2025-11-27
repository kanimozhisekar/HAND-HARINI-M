import os
import numpy as np
import tensorflow as tf
from tensorflow.keras.models import load_model
from tensorflow.keras.layers import Dense, Input
from tensorflow.keras.optimizers import Adam
from sklearn.model_selection import train_test_split

from sentence_transformers import SentenceTransformer

# ---------------------------------
# Load your existing .h5 model
# ---------------------------------
model_path = r"C:/Users/HARINI/Downloads/hand_updated/hand/optimized_ocr_model - Copy.h5"
base_model = load_model(model_path)
print("Loaded model:", model_path)

# ---------------------------------
# Load your real dataset here
# ---------------------------------
# student_answers: list[str]
# marks: list[float/int] → target output
# Example expected format:
# student_answers = [...]  # <-- your dataset
# marks = [...]           # <-- real marks for each answer

# Ensure data is loaded before continuing:
assert len(student_answers) == len(marks), "Data size mismatch!"

# ---------------------------------
# Convert text → BERT embeddings
# ---------------------------------
bert = SentenceTransformer("bert-base-nli-mean-tokens")
X = bert.encode(student_answers)

y = np.array(marks, dtype="float32")

# Train-test split (80/20 recommended)
X_train, X_test, y_train, y_test = train_test_split(
    X, y, test_size=0.2, random_state=42
)

# ---------------------------------
# Attach fully connected head for scoring
# ---------------------------------
input_shape = X_train.shape[1]
input_layer = Input(shape=(input_shape,))

feature_output = base_model(input_layer)
score_output = Dense(1, activation='linear')(feature_output)  # regression for marks

model = tf.keras.Model(input_layer, score_output)

model.compile(
    optimizer=Adam(learning_rate=1e-4),
    loss="mse",       # regression loss for marks
    metrics=["mae"]   # mean absolute error for grading differences
)

model.summary()

# ---------------------------------
# Training
# ---------------------------------
history = model.fit(
    X_train, y_train,
    validation_data=(X_test, y_test),
    epochs=25,
    batch_size=8,
    verbose=1
)

# ---------------------------------
# Save improved model
# ---------------------------------
save_path = r"C:\Users\HARINI\Downloads\hand_updated\hand\final_bert_semantic_model.h5"
model.save(save_path)

print("\nModel updated and saved successfully →", save_path)
