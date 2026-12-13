import os
import time
from dotenv import load_dotenv
load_dotenv()
from langchain_community.document_loaders import PyPDFLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from langchain_qdrant import QdrantVectorStore
from qdrant_client import QdrantClient
from qdrant_client.http.models import Distance, VectorParams
from rag_service.vectorstore.qdrant_client import get_qdrant_client, COLLECTION_NAME


def ingest_course_material(pdf_path: str, collection_name: str = "course_materials", batch_size: int = 50):
    print(f"Loading document: {pdf_path}")
    
    # Load pdf
    loader = PyPDFLoader(pdf_path)
    documents = loader.load()

    # Chunk text
    # 1000 char per chunk, 200 char overlap to preserve context
    text_splitter = RecursiveCharacterTextSplitter(
        chunk_size=1000, 
        chunk_overlap=200
    )
    chunks = text_splitter.split_documents(documents)
    print(f"Created {len(chunks)} chunks.")

    # Init Gemini Embeddings
    # text-embedding-004 (outputs 768 dim)
    embeddings = GoogleGenerativeAIEmbeddings(model="models/gemini-embedding-001")

    # Setup Qdrant Client
    client = get_qdrant_client()
    qdrant_path= './qdrant_data'

    # Create collection if non-exist (Gemini embeddings 768 dimensions)
    try:
        if not client.collection_exists(collection_name):
            print(f"Creating new collection: {collection_name}")
            client.create_collection(
                collection_name=collection_name,
                vectors_config=VectorParams(size=3072, distance=Distance.COSINE),
            )

        vector_store = QdrantVectorStore(
            client=client,
            collection_name=collection_name,
            embedding=embeddings,
        )

        # Upsert in batches 100 req/min
        for i in range(0, len(chunks), batch_size):
            batch = chunks[i : i + batch_size]
            vector_store.add_documents(batch)
            print(f"Embedded chunks {i + 1} to {min(i + batch_size, len(chunks))} / {len(chunks)}")

            if i + batch_size < len(chunks):
                print("Waiting 65s for API rate limit window")
                time.sleep(65)

        print("Ingestion complete! Vectors saved to ./qdrant_data.")
    finally:
        client.close()
    
    print("Ingestion complete! Check your Qdrant Dashboard.")

if __name__ == "__main__":
    # Place a sample course PDF in the same folder or provide the path
    course_pdf = r"C:\Users\Dell\Desktop\Studies\NLP\Chapitre3_Seance3_Finetuning.pdf"
    
    if os.path.exists(course_pdf):
        ingest_course_material(course_pdf)
    else:
        print(f"Error: Could not find {course_pdf}. Please provide a valid PDF file.")