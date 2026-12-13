import os
from qdrant_client import QdrantClient
from qdrant_client.http.models import Distance, VectorParams
from langchain_qdrant import QdrantVectorStore
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from dotenv import load_dotenv
load_dotenv()

# Init the embedding model
embeddings = GoogleGenerativeAIEmbeddings(model="models/gemini-embedding-001")

COLLECTION_NAME = "course_materials"
_qdrant_client: QdrantClient | None = None


def get_qdrant_client() -> QdrantClient:
    global _qdrant_client
    if _qdrant_client is None:
        qdrant_url = os.getenv("QDRANT_URL")
        if qdrant_url:
            _qdrant_client = QdrantClient(
                url=qdrant_url,
                api_key=os.getenv("QDRANT_API_KEY"),
            )
        else:
            # Embedded local storage
            _qdrant_client = QdrantClient(path="./qdrant_data")
    return _qdrant_client


def init_vector_store():
    # Creates the collection if it doesn't exist, or recreates it if dimensions mismatch
    client = get_qdrant_client()
    collections = client.get_collections().collections
    exists = any(c.name == COLLECTION_NAME for c in collections)

    if exists:
        collection_info = client.get_collection(COLLECTION_NAME)
        vectors_config = getattr(collection_info.config.params, "vectors", None)
        current_size = getattr(vectors_config, "size", 0) if vectors_config else 0

        if current_size != 3072:
            print(f"Dimension mismatch detected (Found {current_size}, Expected 3072). Wiping old collection")
            client.delete_collection(collection_name=COLLECTION_NAME)
            exists = False

    if not exists:
        client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=VectorParams(size=3072, distance=Distance.COSINE),
        )
        print(f"Collection '{COLLECTION_NAME}' created successfully with 3072 dimensions")
    else:
        print(f"Collection '{COLLECTION_NAME}' is active and dimensions match.")


def get_qdrant_vector_store() -> QdrantVectorStore:
    # Returns the LangChain wrapper for Qdrant to use in the retrieve node
    return QdrantVectorStore(
        client=get_qdrant_client(),
        collection_name=COLLECTION_NAME,
        embedding=embeddings,
    )


# ensure DB loaded
init_vector_store()