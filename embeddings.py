import os
import time
import tiktoken
from typing import List, Dict, Any, Optional
from llm import embedding_model, embedding_request_kwargs, get_embedding_client
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

class EmbeddingGenerator:
    """Generates embeddings with the configured embedding provider (see llm.py)."""
    
    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        """Initialize the embedding generator.
        
        Args:
            api_key: OpenAI API key. Defaults to environment variable.
            model: The embedding model to use. Defaults to environment variable.
        """
        # Provider (openai / ollama / openai_compatible) and model come from llm.py env config.
        self.model = model or embedding_model()
        self.client = get_embedding_client()
        self._request_kwargs = embedding_request_kwargs(self.model)

        # Initialize tokenizer for the embedding model
        # text-embedding-3-small uses cl100k_base encoding
        self.tokenizer = tiktoken.get_encoding("cl100k_base")
        
        # Set token limits
        self.max_tokens = 8000  # text-embedding-3-small has 8192 token limit, using 8000 to be safe
        
        print(f"Using model {self.model} for embeddings")
    
    def count_tokens(self, text: str) -> int:
        """Count the number of tokens in a text.
        
        Args:
            text: The text to count tokens for.
            
        Returns:
            The number of tokens.
        """
        return len(self.tokenizer.encode(text))
    
    def _embed(self, inputs: List[str], attempts: int = 4) -> List[List[float]]:
        """One embeddings call with backoff on rate limits; validates vector size."""
        delay = 2.0
        for attempt in range(1, attempts + 1):
            try:
                response = self.client.embeddings.create(
                    model=self.model, input=inputs, **self._request_kwargs
                )
                break
            except Exception as e:
                if "rate limit" in str(e).lower() and attempt < attempts:
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise
        vectors = [item.embedding for item in response.data]
        expected = self._request_kwargs.get("dimensions") or int(os.getenv("EMBEDDING_DIMENSIONS", "1536"))
        if vectors and len(vectors[0]) != expected:
            raise ValueError(
                f"Embedding model {self.model} returned {len(vectors[0])} dimensions but the "
                f"database expects {expected}. Set EMBEDDING_DIMENSIONS to match (fresh database), "
                f"or pick a model with {expected} dimensions."
            )
        return vectors

    def generate_embedding(self, text: str) -> List[float]:
        """Generate an embedding for a single text.
        
        Args:
            text: The text to generate an embedding for.
            
        Returns:
            A list of floats representing the embedding.
        """
        # Ensure text is not empty
        if not text or not text.strip():
            raise ValueError("Cannot generate embedding for empty text")
        
        # Check token count
        token_count = self.count_tokens(text)
        
        # If text is within token limit, generate embedding directly
        if token_count <= self.max_tokens:
            try:
                return self._embed([text])[0]
            except Exception as e:
                print(f"Error generating embedding: {e}")
                raise
        else:
            # Text exceeds token limit, use a chunking strategy
            print(f"Text exceeds token limit ({token_count} > {self.max_tokens}). Chunking text...")
            
            # Strategy 1: Use the first chunk that fits within the token limit
            # This is a simple approach - for more sophisticated approaches, consider:
            # - Averaging embeddings of multiple chunks
            # - Using a hierarchical approach (embedding chunks and then combining)
            
            # Tokenize the text
            tokens = self.tokenizer.encode(text)
            
            # Take the first chunk that fits within the limit
            first_chunk_tokens = tokens[:self.max_tokens]
            first_chunk = self.tokenizer.decode(first_chunk_tokens)
            
            print(f"Using first {self.max_tokens} tokens for embedding generation")
            
            try:
                return self._embed([first_chunk])[0]
            except Exception as e:
                print(f"Error generating embedding for chunked text: {e}")
                raise
    
    def generate_batch_embeddings(self, texts: List[str], 
                                 batch_size: int = 10) -> List[List[float]]:
        """Generate embeddings for a batch of texts.
        
        Args:
            texts: List of texts to generate embeddings for.
            batch_size: Number of texts to process in each API call.
            
        Returns:
            List of embeddings, one for each input text.
        """
        if not texts:
            return []
        
        all_embeddings = []
        
        # Process in batches to avoid rate limits
        for i in range(0, len(texts), batch_size):
            batch = texts[i:i+batch_size]
            
            # Filter out empty texts
            valid_batch = [text for text in batch if text and text.strip()]
            valid_indices = [j for j, text in enumerate(batch) if text and text.strip()]
            
            if not valid_batch:
                # If all texts in this batch are empty, add None for each
                all_embeddings.extend([None] * len(batch))
                continue
            
            # Process each text in the batch to ensure it's within token limits
            processed_batch = []
            for text in valid_batch:
                token_count = self.count_tokens(text)
                if token_count > self.max_tokens:
                    # Truncate text to fit within token limit
                    tokens = self.tokenizer.encode(text)
                    truncated_tokens = tokens[:self.max_tokens]
                    truncated_text = self.tokenizer.decode(truncated_tokens)
                    processed_batch.append(truncated_text)
                    print(f"Truncated text from {token_count} to {self.max_tokens} tokens")
                else:
                    processed_batch.append(text)
            
            try:
                vectors = self._embed(processed_batch)

                # Create a list of None values for this batch
                batch_embeddings = [None] * len(batch)

                # Fill in the embeddings for valid texts
                for idx, vector in zip(valid_indices, vectors):
                    batch_embeddings[idx] = vector
                
                all_embeddings.extend(batch_embeddings)
                
                # Sleep to avoid rate limits
                if i + batch_size < len(texts):
                    time.sleep(0.5)
                
            except Exception as e:
                print(f"Error generating batch embeddings: {e}")
                # _embed already retried rate limits; mark this batch as failed.
                all_embeddings.extend([None] * len(batch))
        
        return all_embeddings 